"""Measurement module to provide and store measurements.

This module provides a `Measurement` class to manage and update a sequence of
data records for measurements.

The measurements can be added programmatically or imported from a file or JSON string.
"""

import asyncio
import json
import math
import stat
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Literal, Optional

import numpy as np
import pandas as pd
from loguru import logger
from numpydantic import NDArray, Shape
from pydantic import Field, computed_field, model_validator
from pydantic_core import to_json

from akkudoktoreos.config.configabc import SettingsBaseModel
from akkudoktoreos.core.coreabc import SingletonMixin
from akkudoktoreos.core.dataabc import DataImportMixin, DataRecord, DataSequence
from akkudoktoreos.core.databaseabc import DatabaseTimestamp
from akkudoktoreos.measurement.batterycapacity import (
    BatteryCapacityEstimate,
    BatteryCapacityRequest,
    estimate_capacity,
)
from akkudoktoreos.measurement.energy import EnergyInterval, valid_reading
from akkudoktoreos.measurement.household import HouseholdSettings, household_intervals
from akkudoktoreos.measurement.quality import MeasurementSample, SampleQuality
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    Duration,
    compare_datetimes,
    to_datetime,
    to_duration,
)

# Limits of one quality-aware energy query (`Measurement.energy_intervals`).
ENERGY_QUERY_MAX_SECONDS = 31 * 86400
ENERGY_QUERY_MAX_INTERVALS = 10000


def _file_signature(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _write_replacing(
    temporary_path: Path, path: Path, payload: str
) -> tuple[int, int, int, int] | None:
    """Write ``payload`` to ``temporary_path``, then replace ``path`` with it.

    The previous file stays intact until the new one is completely written.
    """
    temporary_path.write_text(payload, encoding="utf-8", newline="\n")
    temporary_path.replace(path)
    # An external writer can edit the installed file before stat, even keeping its
    # size and mtime. Verify the contents after stat before trusting that signature.
    # Limit the extra memory to one block regardless of the history length.
    try:
        signature = _file_signature(path)
        if signature is None:
            return None
        with path.open(encoding="utf-8", newline="") as stream:
            offset = 0
            while block := stream.read(64 * 1024):
                if not payload.startswith(block, offset):
                    return None
                offset += len(block)
            return signature if offset == len(payload) else None
    except (OSError, UnicodeError):
        # The write succeeded. If we cannot verify it, retry on the next save.
        return None


@dataclass(frozen=True)
class MeterPeriod:
    """Period that every meter of a group reports.

    Attributes:
        first: Latest first valid reading across the meters.
        last: Earliest last valid reading across the meters.
        last_key: Meter whose last reading ends the period.
    """

    first: DateTime
    last: DateTime
    last_key: str


class MeasurementChannelSettings(SettingsBaseModel):
    """Meaning of a raw measurement channel; no conversion is performed on storage."""

    quantity: Literal["power", "cumulative_energy", "interval_energy", "temperature", "presence"]
    unit: Literal["W", "kW", "Wh", "kWh", "degC", "1"]
    integration_method: Optional[Literal["hold", "linear"]] = None
    max_gap_seconds: Optional[int] = Field(default=None, gt=0, strict=True)
    interval_seconds: Optional[int] = Field(default=None, gt=0, strict=True)
    timestamp_reference: Optional[Literal["start", "end"]] = None

    @model_validator(mode="after")
    def validate_semantics(self) -> "MeasurementChannelSettings":
        """Reject ambiguous units and time semantics before accepting a channel."""
        if self.quantity in ("temperature", "presence"):
            expected_unit = "degC" if self.quantity == "temperature" else "1"
            if self.unit != expected_unit:
                raise ValueError(f"{self.quantity} channels require unit {expected_unit}.")
            if any(
                value is not None
                for value in (
                    self.integration_method,
                    self.max_gap_seconds,
                    self.interval_seconds,
                    self.timestamp_reference,
                )
            ):
                raise ValueError(
                    "Temperature and presence channels do not define energy integration."
                )
            return self
        if self.quantity == "power":
            if self.unit not in ("W", "kW"):
                raise ValueError("Power channels require W or kW.")
            if self.integration_method is None or self.max_gap_seconds is None:
                raise ValueError("Power channels require integration_method and max_gap_seconds.")
        else:
            if self.unit not in ("Wh", "kWh"):
                raise ValueError("Energy channels require Wh or kWh.")
            if self.integration_method is not None:
                raise ValueError("integration_method is only applicable to power channels.")
        if self.quantity == "interval_energy":
            if self.interval_seconds is None or self.timestamp_reference is None:
                raise ValueError(
                    "Interval energy requires interval_seconds and timestamp_reference."
                )
            if self.max_gap_seconds is not None:
                raise ValueError("Interval energy uses explicit intervals, not max_gap_seconds.")
        elif self.interval_seconds is not None or self.timestamp_reference is not None:
            raise ValueError("Interval metadata is only applicable to interval_energy channels.")
        return self


# Longest gap [s] over which the reading of a heat-source power sensor without its own
# `channels` entry holds; see `sensor_channel`.
SENSOR_POWER_MAX_GAP_SECONDS = 600


def sensor_channel(
    quantity: Literal["temperature", "presence", "power"],
) -> MeasurementChannelSettings:
    """Return the channel of a heat-source or thermal-zone sensor without own channel entry.

    The setting that names the sensor says what it measures: temperatures are in degC,
    presence is 0 or 1, and powers are in W. A power reading holds until the next one, for
    at most `SENSOR_POWER_MAX_GAP_SECONDS`.

    Args:
        quantity: What the sensor measures.

    Returns:
        The channel of the sensor.
    """
    if quantity == "power":
        return MeasurementChannelSettings(
            quantity="power",
            unit="W",
            integration_method="hold",
            max_gap_seconds=SENSOR_POWER_MAX_GAP_SECONDS,
        )
    if quantity == "presence":
        return MeasurementChannelSettings(quantity="presence", unit="1")
    return MeasurementChannelSettings(quantity="temperature", unit="degC")


class MeasurementCommonSettings(SettingsBaseModel):
    """Measurement Configuration."""

    historic_hours: Optional[int] = Field(
        default=2 * 365 * 24,
        ge=0,
        json_schema_extra={
            "description": "Number of hours into the past for measurement data",
            "examples": [2 * 365 * 24],
        },
    )

    channels: dict[str, MeasurementChannelSettings] = Field(
        default_factory=dict,
        json_schema_extra={
            "description": "Typed raw measurement channels keyed by measurement key."
        },
    )

    household: Optional[HouseholdSettings] = Field(
        default=None,
        json_schema_extra={
            "description": "Optional household energy balance definition.",
            "examples": [None],
        },
    )
    energy_context_seconds: int = Field(default=86400, gt=0, le=604800, strict=True)

    @model_validator(mode="after")
    def validate_channels(self) -> "MeasurementCommonSettings":
        """Preserve the kWh meter contract of legacy keys and avoid record collisions."""
        for key, channel in self.channels.items():
            if (
                not key
                or key != key.strip()
                or key.startswith("_")
                or hasattr(DataRecord, key)
                or key in DataRecord.model_fields
                or key == "sample_quality"
            ):
                raise ValueError(f"Invalid or reserved measurement channel key: {key!r}")
            for name in type(self).model_fields:
                if name.endswith("_emr_keys") and key in (getattr(self, name) or []):
                    if channel.quantity != "cumulative_energy" or channel.unit != "kWh":
                        raise ValueError(
                            f"Legacy meter key {key!r} must remain cumulative_energy in kWh."
                        )
        if self.household is not None:
            for item in self.household.inputs:
                if item.key not in self.keys:
                    raise ValueError(f"Unknown household measurement key: {item.key!r}")
        return self

    load_emr_keys: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": "The keys of the measurements that are energy meter readings of a load [kWh].",
            "examples": [["load0_emr"]],
        },
    )

    grid_export_emr_keys: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": "The keys of the measurements that are energy meter readings of energy export to grid [kWh].",
            "examples": [["grid_export_emr"]],
        },
    )

    grid_import_emr_keys: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": "The keys of the measurements that are energy meter readings of energy import from grid [kWh].",
            "examples": [["grid_import_emr"]],
        },
    )

    pv_production_emr_keys: Optional[list[str]] = Field(
        default=None,
        json_schema_extra={
            "description": "The keys of the measurements that are PV production energy meter readings [kWh].",
            "examples": [["pv1_emr"]],
        },
    )

    emr_max_gap_seconds: Optional[int] = Field(
        default=10800,
        gt=0,
        strict=True,
        json_schema_extra={
            "description": (
                "Longest gap between two readings of a `*_emr_keys` meter [s] whose energy "
                "is spread evenly over the gap. A longer gap has no energy value (unknown) "
                "instead. A meter with its own `channels` entry uses that entry's "
                "`max_gap_seconds`. None spreads every gap evenly."
            ),
            "examples": [10800, None],
        },
    )

    ## Computed fields
    @computed_field  # type: ignore[prop-decorator]
    @property
    def keys(self) -> list[str]:
        """The keys of the measurements that can be stored."""
        key_list = list(self.channels)
        for key in self.__class__.model_fields.keys():
            if key.endswith("_keys") and (value := getattr(self, key)):
                key_list.extend(value)
        return sorted(set(key_list))


def _is_infinite(value: Any) -> bool:
    return isinstance(value, (float, np.floating)) and math.isinf(value)


def _text_to_number(text: str | float) -> Optional[float]:
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


class MeasurementDataRecord(DataRecord):
    """Represents a measurement data record containing various measurements at a specific datetime."""

    sample_quality: dict[str, SampleQuality] = Field(default_factory=dict)

    @classmethod
    def record_keys(cls) -> list[str]:
        """Quality is stored alongside values, not exposed as a numeric channel."""
        return [key for key in super().record_keys() if key != "sample_quality"]

    @classmethod
    def record_keys_writable(cls) -> list[str]:
        """Only the typed sample path writes quality, never numeric import paths."""
        return [key for key in super().record_keys_writable() if key != "sample_quality"]

    def __setattr__(self, key: str, value: Any) -> None:
        """Set a field or channel value.

        The quality describes the replaced reading: a new channel value has none until it is
        given. Use `set_sample` to set a value with its quality.
        """
        super().__setattr__(key, value)
        if key not in type(self).model_fields:
            self.sample_quality.pop(key, None)

    def has_sample(self, key: str) -> bool:
        """Tell if the record holds a sample of the channel.

        A series removes a reading by setting it to NaN. An explicit null sample has a quality.
        """
        if key not in self.configured_data:
            return False
        value = self.configured_data[key]
        removed = isinstance(value, float) and math.isnan(value)
        return not removed or key in self.sample_quality

    def set_sample(self, key: str, value: Any, quality: SampleQuality) -> None:
        """Set a channel value together with the quality of this reading.

        Setting the value alone drops the quality of the replaced reading (see
        `__setattr__`); this sets both in one step.
        """
        setattr(self, key, value)
        self.sample_quality[key] = quality

    def __delattr__(self, key: str) -> None:
        """Delete a field or channel value together with its quality."""
        super().__delattr__(key)
        if key not in type(self).model_fields:
            self.sample_quality.pop(key, None)

    @classmethod
    def configured_data_keys(cls) -> Optional[list[str]]:
        """Return the keys for the configured field like data."""
        keys = list(cls.config.measurement.keys)
        # Add measurment keys that are needed/ handled by the resource/ device simulations.
        device_keys = cls.config.devices.measurement_keys
        if device_keys:
            keys.extend(device_keys)
        # The zones of the thermal planning read their sensors from the measurements too.
        if cls.config.thermal is not None:
            keys.extend(cls.config.thermal.measurement_keys)
        # A sensor that also has a `channels` entry, or is used twice, is one key.
        return list(dict.fromkeys(keys))


class Measurement(SingletonMixin, DataImportMixin, DataSequence[MeasurementDataRecord]):
    """Singleton class that holds measurement data records.

    Measurements can be provided programmatically or read from JSON string or file.
    """

    records: list[MeasurementDataRecord] = Field(
        default_factory=list, json_schema_extra={"description": "list of measurement data records"}
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if hasattr(self, "_initialized"):
            return
        super().__init__(*args, **kwargs)

    @property
    def _reported_warnings(self) -> set[str]:
        """Topics of conditions already warned about; see `_warn_once`.

        Created lazily and cached on the instance, like the record locks.
        """
        try:
            return object.__getattribute__(self, "_reported_warnings_instance")
        except AttributeError:
            reported: set[str] = set()
            object.__setattr__(self, "_reported_warnings_instance", reported)
            return reported

    def _warn_once(self, topics: str | Iterable[str], message: str, level: str = "WARNING") -> None:
        """Log a lasting condition once at ``level``, then as debug until it clears.

        Args:
            topics: Identity of the condition, e.g. ``"meter-silent:<consumer>:<key>"``;
                several topics log at ``level`` when any of them is new.
            message: Log message.
            level: Log level of the first message.
        """
        topic_set = {topics} if isinstance(topics, str) else set(topics)
        if topic_set <= self._reported_warnings:
            logger.debug(message)
        else:
            self._reported_warnings.update(topic_set)
            logger.log(level, message)

    def _clear_warning(self, topic: str) -> None:
        """Forget a condition, so it is warned about again when it comes back."""
        self._reported_warnings.discard(topic)

    def _report_ignored_import_keys(self, keys: list[str]) -> None:
        """Warn once about each key that is not configured, e.g. a misspelled one."""
        # A key prefix leaves out configured keys, too.
        unknown = [key for key in keys if key not in self.record_keys_writable]
        if not unknown:
            return
        allowed = sorted(key for key in self.record_keys_writable if key != "date_time")
        for key in unknown:
            self._warn_once(
                f"unknown-key:{key}",
                f"Measurement {key!r} ignored, the key is not configured. Allowed keys: {allowed}.",
            )

    def report_conversion_failure(self, consumer: str, message: str) -> None:
        """Log a failed meter energy conversion of ``consumer`` once per failure streak.

        The first failure logs as error, repeated failures as debug until
        `clear_conversion_failure` reports a successful conversion.

        Args:
            consumer: Conversion path, e.g. ``"LoadAkkudoktorAdjusted"``.
            message: Log message, including the conversion error.
        """
        self._warn_once(f"conversion-failed:{consumer}", message, level="ERROR")

    def clear_conversion_failure(self, consumer: str) -> None:
        """End the failure streak of ``consumer`` after a successful conversion."""
        self._clear_warning(f"conversion-failed:{consumer}")

    def _measurement_file_path(self) -> Optional[Path]:
        """Path to measurements file (may be used optional to database)."""
        try:
            return self.config.general.data_folder_path / "measurement.json"
        except Exception:
            logger.error(
                "Path for measurements is missing. Please configure data folder path or database!"
            )
        return None

    def _interval_count(
        self, start_datetime: DateTime, end_datetime: DateTime, interval: Duration
    ) -> int:
        """Calculate number of intervals between two datetimes.

        Args:
            start_datetime: Starting datetime
            end_datetime: Ending datetime
            interval: Time duration for each interval

        Returns:
            Number of intervals as integer

        Raises:
            ValueError: If end_datetime is before start_datetime
            ValueError: If interval is zero or negative
        """
        if end_datetime < start_datetime:
            raise ValueError("end_datetime must be after start_datetime")

        if interval.total_seconds() <= 0:
            raise ValueError("interval must be positive")

        # Calculate difference in seconds
        diff_seconds = end_datetime.diff(start_datetime).total_seconds()
        interval_seconds = interval.total_seconds()

        # Return ceiling of division to include partial intervals
        return int(np.ceil(diff_seconds / interval_seconds))

    def _convert_text(
        self, values_by_key: Mapping[str, Sequence[Any] | np.ndarray]
    ) -> dict[str, Sequence[Any] | np.ndarray]:
        """Convert numbers sent as text. Other text becomes None, so the other values are kept.

        An infinite number is no usable value either, and handled like the text "inf".

        Raises:
            ValueError: If there is text and not a single usable value.
        """
        converted: dict[str, Sequence[Any] | np.ndarray] = {}
        ignored: dict[str, str] = {}
        for key, values in values_by_key.items():
            converted[key] = values
            texts = {value for value in values if isinstance(value, str) or _is_infinite(value)}
            if texts:
                numbers = {text: _text_to_number(text) for text in texts}
                converted[key] = [
                    numbers[value] if isinstance(value, str) or _is_infinite(value) else value
                    for value in values
                ]
                invalid = sorted(str(text) for text, number in numbers.items() if number is None)
                if invalid:
                    ignored[key] = invalid[0][:50]

        if ignored and all(pd.isna(value) for values in converted.values() for value in values):
            raise ValueError(f"No usable measurement value, text is no number: {ignored}")
        for key in converted:
            topic = f"text-value:{key}"
            if key in ignored:
                self._warn_once(topic, f"Measurement '{key}': ignored text {ignored[key]!r}.")
            else:
                self._clear_warning(topic)
        return converted

    async def _update_value(self, date: DateTime, *args: Any, **kwargs: Any) -> None:
        """Update values, see `DataSequence._update_value`. An infinite number is refused."""
        values: dict[str, Any] = {}
        if len(args) == 1 and isinstance(args[0], dict):
            values |= args[0]
        elif len(args) == 2:
            values[args[0]] = args[1]
        # A keyword argument replaces the same key of the other arguments, also when stored.
        values |= kwargs
        for key, value in values.items():
            if _is_infinite(value):
                raise ValueError(f"Measurement '{key}': {value} is not a finite number.")
        await super()._update_value(date, *args, **kwargs)

    async def _key_from_series(self, key: str, series: pd.Series) -> None:
        """Store a series, see `DataSequence._key_from_series`. Text is no value."""
        values = series.tolist()
        numbers = self._convert_text({key: values})[key]
        if numbers is not values:
            keep = [number is not None or value is None for number, value in zip(numbers, values)]
            kept = pd.Series(numbers, index=series.index, dtype=object)[keep]
            series = pd.Series(kept.to_numpy(dtype=float, na_value=np.nan), index=kept.index)
        await super()._key_from_series(key, series)

    async def _store_import_values(
        self,
        value_datetimes: list[DateTime],
        import_values: Mapping[str, Sequence[Any] | np.ndarray],
        interval: Duration,
    ) -> None:
        """Store imported values, see `DataImportMixin._store_import_values`. Text is no value."""
        await super()._store_import_values(
            value_datetimes, self._convert_text(import_values), interval
        )

    async def import_samples(self, samples: list[MeasurementSample]) -> None:
        """Validate the whole batch before replacing samples; omitted keys stay untouched."""
        validated = [MeasurementSample.model_validate(sample.model_dump()) for sample in samples]
        for sample in validated:
            channel = self.measurement_channel(sample.key)
            if (
                channel.quantity == "presence"
                and sample.value is not None
                and sample.value not in (0, 1)
            ):
                raise ValueError("Presence samples require 0, 1 or null; unknown is not absence.")
        for sample in validated:
            dt = to_datetime(sample.date_time)
            # Under one lock: no other writer interleaves between the value and its quality.
            async with self._record_lock:
                await self._update_value(dt, sample.key, sample.value)
                record = await self.db_get_record(DatabaseTimestamp.from_datetime(dt))
                if not isinstance(record, MeasurementDataRecord):
                    raise RuntimeError("Measurement sample was not stored.")
                record.set_sample(sample.key, sample.value, sample.quality.model_copy(deep=True))
                await self.db_mark_dirty_record(record)

    async def get_samples(
        self,
        key: str,
        start: datetime,
        end: datetime,
        *,
        max_samples: int = 100000,
    ) -> list[MeasurementSample]:
        """Read bounded raw channel history with original times and sample quality.

        The range is half-open and limited to 90 days. Only explicitly stored
        samples for this key are returned; other channel timestamps introduce
        neither synthetic values nor absence. Null and quality are preserved.
        """
        self.measurement_channel(key)
        if any(dt.tzinfo is None or dt.utcoffset() is None for dt in (start, end)):
            raise ValueError("Explicit timezone required.")
        if not 0 < end.timestamp() - start.timestamp() <= 90 * 86400:
            raise ValueError("Require a positive range of at most 90 days.")
        if type(max_samples) is not int or not 0 < max_samples <= 250000:
            raise ValueError("max_samples must be a positive integer at most 250000.")
        result: list[MeasurementSample] = []
        async for record in self.db_iterate_records(
            DatabaseTimestamp.from_datetime(to_datetime(start)),
            DatabaseTimestamp.from_datetime(to_datetime(end)),
        ):
            if record.has_sample(key) and record.date_time is not None:
                if len(result) >= max_samples:
                    raise ValueError(f"More than {max_samples} samples; request a shorter range.")
                result.append(
                    MeasurementSample(
                        date_time=record.date_time,
                        key=key,
                        value=record.configured_data[key],
                        quality=record.sample_quality.get(key, SampleQuality()).model_copy(
                            deep=True
                        ),
                    )
                )
        return result

    async def insert_by_datetime(self, record: MeasurementDataRecord) -> None:
        """Merge quality by channel as well as the ordinary measurement fields."""
        await super().insert_by_datetime(record)
        if (
            isinstance(record, MeasurementDataRecord)
            and record.sample_quality
            and record.date_time is not None
        ):
            stored = await self.db_get_record(DatabaseTimestamp.from_datetime(record.date_time))
            if not isinstance(stored, MeasurementDataRecord):
                raise RuntimeError("Measurement record was not stored.")
            stored.sample_quality = stored.sample_quality | record.sample_quality
            await self.db_mark_dirty_record(stored)

    def measurement_channel(self, key: str) -> MeasurementChannelSettings:
        """Resolve the typed raw channel of a measurement key.

        A `channels` entry comes first. A legacy `*_emr_keys` meter is a cumulative kWh
        meter. A sensor of a heat source or thermal zone gets the channel of what its
        setting measures (see `sensor_channel`).

        Args:
            key: Measurement key.

        Returns:
            The channel of the key.

        Raises:
            ValueError: If none of these defines the key.
        """
        channel = self.config.measurement.channels.get(key)
        if channel is not None:
            return channel
        for name in type(self.config.measurement).model_fields:
            if name.endswith("_emr_keys") and key in (getattr(self.config.measurement, name) or []):
                return MeasurementChannelSettings(
                    quantity="cumulative_energy",
                    unit="kWh",
                    max_gap_seconds=self.config.measurement.emr_max_gap_seconds,
                )
        if self.config.thermal is not None:
            zone_quantity = self.config.thermal.measurement_quantities.get(key)
            if zone_quantity is not None:
                return sensor_channel(zone_quantity)
        for source in (self.config.devices.heat_sources or {}).values():
            source_quantity = source.measurement_quantities.get(key)
            if source_quantity is not None:
                return sensor_channel(source_quantity)
        raise ValueError(f"No measurement channel definition for {key!r}.")

    def _energy_channel(self, key: str) -> MeasurementChannelSettings:
        channel = self.measurement_channel(key)
        if channel.quantity not in ("power", "cumulative_energy", "interval_energy"):
            raise ValueError(f"Measurement channel {key!r} does not represent power or energy.")
        return channel

    def _energy_bounds(
        self,
        start: datetime,
        end: datetime,
        channels: Iterable[MeasurementChannelSettings] = (),
    ) -> tuple[DatabaseTimestamp, DatabaseTimestamp]:
        """Store bounds including the configured context, at database precision.

        With ``channels``, the bounds also hold every overlap partner of an interval
        energy reading that touches the period. Such a reading's source interval of
        duration ``d`` intersects [start, end), and its partners start less than ``d``
        before or after it: referenced to the interval start they lie in
        (start - 2d, end + d), referenced to the end in (start - d, end + 2d). The
        configured context is kept where it reaches further.

        Args:
            start: Start of the period.
            end: End of the period.
            channels: Channels whose overlaps are to be detected.

        Returns:
            Start and exclusive end of the store read.
        """
        if any(dt.tzinfo is None or dt.utcoffset() is None for dt in (start, end)):
            raise ValueError("Explicit timezone required.")
        left = to_datetime(start, in_timezone="UTC")
        right = to_datetime(end, in_timezone="UTC")
        if compare_datetimes(right, left).le:
            raise ValueError("Energy queries require a positive range.")
        before = after = self.config.measurement.energy_context_seconds
        for channel in channels:
            duration = channel.interval_seconds
            if channel.quantity != "interval_energy" or duration is None:
                continue
            reach = (2 * duration, duration)
            if channel.timestamp_reference == "end":
                reach = reach[::-1]
            before, after = max(before, reach[0]), max(after, reach[1])
        return (
            DatabaseTimestamp.from_datetime(left.subtract(seconds=before)),
            DatabaseTimestamp.from_datetime(right.add(seconds=after, microseconds=1)),
        )

    async def cumulative_meter_intervals(
        self, keys: list[str], windows: list[tuple[DateTime, DateTime, int]]
    ) -> list[dict[str, list[EnergyInterval]] | ValueError]:
        """Integrate cumulative meters on independent grids from one bounded read.

        Args:
            keys: Cumulative energy channels.
            windows: Start, exclusive end and interval seconds per grid.

        Returns:
            Intervals per meter in input window order, with the same boundary
            readings and accumulation order as separate conversions. A failed
            integration returns its ValueError only for the affected window.
        """
        from akkudoktoreos.measurement.energy import (
            _energy_segments,
            _integrate_energy_segments,
        )

        if not windows:
            return []
        channels = {key: self._energy_channel(key) for key in keys}
        if any(channel.quantity != "cumulative_energy" for channel in channels.values()):
            raise ValueError("Shared meter windows require cumulative energy channels.")
        bounds = []
        for start, end, seconds in windows:
            if type(seconds) is not int or seconds <= 0:
                raise ValueError("Positive integer interval_seconds required.")
            bounds.append(self._energy_bounds(start, end))

        points: dict[str, list[tuple[float, float | None]]] = {key: [] for key in channels}
        quality: dict[str, dict[float, SampleQuality]] = {key: {} for key in channels}
        async for record in self.db_iterate_records(
            min(left for left, _ in bounds), max(right for _, right in bounds)
        ):
            if record.date_time is None:
                continue
            stamp = record.date_time.timestamp()
            for key in channels:
                if record.has_sample(key):
                    points[key].append((stamp, record.configured_data[key]))
                if key in record.sample_quality:
                    quality[key][stamp] = record.sample_quality[key]

        results: list[dict[str, list[EnergyInterval]] | ValueError] = [{} for _ in windows]
        for key, channel in channels.items():
            stamps = [stamp for stamp, _ in points[key]]
            slices = []
            for (start, end, _), (left, right) in zip(windows, bounds, strict=True):
                # As in _energy_converter, allow one adjacent reading per side,
                # but only if this window's own store read would have seen it.
                first = bisect_left(stamps, left.to_datetime().timestamp())
                stop = bisect_left(stamps, right.to_datetime().timestamp())
                lo = max(first, bisect_left(stamps, start.timestamp()) - 1)
                hi = min(stop, bisect_right(stamps, end.timestamp()) + 1)
                slices.append((lo, hi))
            offset = min(lo for lo, _ in slices)
            limit = max(hi for _, hi in slices)
            segments = _energy_segments(points[key][offset:limit], channel, quality[key])
            for index, ((start, end, seconds), (lo, hi)) in enumerate(
                zip(windows, slices, strict=True)
            ):
                result = results[index]
                if isinstance(result, ValueError):
                    continue
                # Both endpoints must be in [lo, hi). Empty slices have no segments.
                try:
                    result[key] = _integrate_energy_segments(
                        segments[lo - offset : max(lo, hi - 1) - offset],
                        channel,
                        start.timestamp(),
                        end.timestamp(),
                        seconds,
                        quality[key],
                    )
                except ValueError as exc:
                    results[index] = exc
        return results

    async def _energy_converter(
        self,
        keys: list[str],
        start: datetime,
        end: datetime,
    ) -> Callable[[str, datetime, datetime, int], list[EnergyInterval]]:
        """Load a window once, including configured boundary context.

        Interval energy readings whose source intervals overlap are classified once
        per channel, before any slicing, and excluded from the conversion with the
        flag ``overlapping_samples``. To find the partner of a reading at the edge,
        the store is read beyond the configured context where needed
        (`_energy_bounds`); readings outside the context only serve this
        classification and contribute no energy or coverage. Each channel with an
        overlap that touches the window is warned about once per call.

        The query limits that protect the API are checked by the public wrappers
        (`_check_energy_query`), not here.

        Args:
            keys: Energy channels to convert.
            start: Start of the window.
            end: End of the window.

        Returns:
            Converter from a channel and a sub-window to energy intervals.
        """
        from akkudoktoreos.measurement.energy import (
            energy_intervals,
            overlapping_readings,
        )

        bounds = self._energy_bounds(start, end)
        channels = {key: self._energy_channel(key) for key in keys}
        loaded: list[tuple[DateTime, MeasurementDataRecord]] = [
            (record.date_time, record)
            async for record in self.db_iterate_records(
                *self._energy_bounds(start, end, channels.values())
            )
            if record.date_time is not None
        ]
        # Readings outside the configured context only serve the overlap detection.
        records = [
            record
            for stamp, record in loaded
            if bounds[0] <= DatabaseTimestamp.from_datetime(stamp) < bounds[1]
        ]
        overlapping = {
            key: overlapping_readings(
                [stamp.timestamp() for stamp, record in loaded if record.has_sample(key)],
                channel,
            )
            for key, channel in channels.items()
        }
        samples = {
            key: [
                (record.date_time, record.configured_data[key])
                for record in records
                if record.has_sample(key) and record.date_time is not None
            ]
            for key in keys
        }
        quality = {
            key: {
                record.date_time.timestamp(): record.sample_quality[key]
                for record in records
                if key in record.sample_quality and record.date_time is not None
            }
            for key in keys
        }
        timestamps = {key: [dt.timestamp() for dt, _ in values] for key, values in samples.items()}
        for key, channel in channels.items():
            self._warn_overlapping_readings(
                key, channel, sorted(overlapping[key].intersection(timestamps[key])), start, end
            )

        def convert(
            key: str, left: datetime, right: datetime, interval_seconds: int
        ) -> list[EnergyInterval]:
            lo = max(0, bisect_left(timestamps[key], left.timestamp()) - 1)
            hi = bisect_right(timestamps[key], right.timestamp()) + 1
            return energy_intervals(
                samples[key][lo:hi],
                channels[key],
                left,
                right,
                interval_seconds,
                quality[key],
                overlapping[key],
            )

        return convert

    @staticmethod
    def _warn_overlapping_readings(
        key: str,
        channel: MeasurementChannelSettings,
        overlapping: list[float],
        start: datetime,
        end: datetime,
    ) -> None:
        """Warn about excluded overlapping readings whose source intervals touch the window.

        Args:
            key: Channel key.
            channel: Channel of the readings.
            overlapping: Times of the excluded readings [epoch seconds], sorted.
            start: Start of the window.
            end: End of the window.
        """
        duration = channel.interval_seconds
        if not overlapping or duration is None:
            return
        offset = 0 if channel.timestamp_reference == "start" else duration
        left, right = start.timestamp(), end.timestamp()
        touching = [t for t in overlapping if t - offset < right and t - offset + duration > left]
        if not touching:
            return
        first = to_datetime(touching[0] - offset, in_timezone="UTC")
        last = to_datetime(touching[-1] - offset + duration, in_timezone="UTC")
        readings = "1 reading" if len(touching) == 1 else f"{len(touching)} readings"
        logger.warning(
            f"Overlapping source energy intervals for {key!r}: {readings} between {first} "
            f"and {last} excluded; the affected intervals are flagged 'overlapping_samples'."
        )

    @staticmethod
    def _check_energy_query(start: datetime, end: datetime, interval_seconds: int) -> None:
        """Enforce the limits of one public energy query (31 days, 10000 intervals).

        Raises:
            ValueError: If the query exceeds a limit.
        """
        seconds = to_datetime(start).diff(to_datetime(end), False).total_seconds()
        if not 0 < seconds <= ENERGY_QUERY_MAX_SECONDS:
            raise ValueError("Energy queries require a positive range of at most 31 days.")
        if type(interval_seconds) is not int or interval_seconds <= 0:
            raise ValueError("Positive integer interval_seconds required.")
        if seconds / interval_seconds > ENERGY_QUERY_MAX_INTERVALS:
            raise ValueError("At most 10000 output intervals per query.")

    async def household_intervals(
        self, start_datetime: datetime, end_datetime: datetime, interval_seconds: int = 900
    ) -> dict[str, list[EnergyInterval]]:
        """Return site, household without EV, and base without configured devices."""
        settings = self.config.measurement.household
        if settings is None:
            raise ValueError("No household balance configured.")
        # Revalidate references even after an in-place configuration mutation.
        settings = HouseholdSettings.model_validate(settings.model_dump())
        self._check_energy_query(start_datetime, end_datetime, interval_seconds)
        convert = await self._energy_converter(
            [item.key for item in settings.inputs], start_datetime, end_datetime
        )
        return household_intervals(
            settings, convert, start_datetime, end_datetime, interval_seconds
        )

    async def energy_intervals(
        self,
        key: str,
        start_datetime: datetime,
        end_datetime: datetime,
        interval_seconds: int = 900,
    ) -> list[EnergyInterval]:
        """Convert a typed channel; load and PV energy use the same conversion.

        Read only explicitly stored values for this key: another channel's timestamp
        must not introduce a synthetic outage. Explicit null values remain barriers.
        """
        self._check_energy_query(start_datetime, end_datetime, interval_seconds)
        convert = await self._energy_converter([key], start_datetime, end_datetime)
        return convert(key, start_datetime, end_datetime, interval_seconds)

    async def meter_energy_kwh(
        self,
        keys: list[str],
        start_datetime: DateTime,
        end_datetime: DateTime,
        interval: Duration,
    ) -> dict[str, NDArray[Shape["*"], float]]:
        """Energy per interval of energy channels, read from the store once.

        Uses the quality-aware conversion (`energy_intervals`): a cumulative meter is
        interpolated at the interval boundaries, so a meter reporting at arbitrary
        stamps yields exactly the energy of each interval. The records of the whole
        period are loaded once for all channels, so a gap converts the same way
        wherever it lies in the period.

        Args:
            keys: Energy channels, e.g. configured meter reading keys.
            start_datetime: Start of the first interval; intervals start here.
            end_datetime: End of the period. A last partial interval is extended to a
                full interval.
            interval: Interval length, a positive whole number of seconds.

        Returns:
            Energy in kWh per interval for each key, NaN where the channel does not
            fully cover the interval (before its first or after its last reading, a
            reset, or a gap longer than the channel's ``max_gap_seconds``; for a
            ``*_emr_keys`` meter without own channel ``emr_max_gap_seconds``).

        Raises:
            ValueError: If the period or interval is invalid or a key has no energy
                channel definition.
        """
        interval_seconds = int(interval.total_seconds())
        if interval_seconds <= 0 or interval_seconds != interval.total_seconds():
            raise ValueError("Interval must be a positive whole number of seconds.")
        size = self._interval_count(start_datetime, end_datetime, interval)
        if size == 0:
            return {key: np.zeros(0) for key in keys}
        period_end = start_datetime.add(seconds=size * interval_seconds)
        convert = await self._energy_converter(keys, start_datetime, period_end)
        return {
            key: self.intervals_to_kwh(convert(key, start_datetime, period_end, interval_seconds))
            for key in keys
        }

    @staticmethod
    def intervals_to_kwh(slots: list[EnergyInterval]) -> np.ndarray:
        """Return kWh per complete slot and NaN for missing or partial energy."""
        return np.asarray(
            [np.nan if slot.energy_wh is None else slot.energy_wh / 1000.0 for slot in slots],
            dtype=float,
        )

    def _valid_reading_keys(self, record: MeasurementDataRecord, keys: Iterable[str]) -> list[str]:
        """Keys of ``record`` that carry a valid reading.

        Uses the reading rule of the energy conversion (`valid_reading`).
        """
        if record.date_time is None:
            return []
        return [
            key
            for key in keys
            if valid_reading(record.configured_data.get(key), record.sample_quality.get(key))
            is not None
        ]

    async def latest_reading(
        self, key: str, target_datetime: DateTime, max_age: Duration
    ) -> Optional[float]:
        """Latest valid reading of a channel at or before a datetime.

        Readings that are not finite numbers or are marked invalid or unavailable are
        skipped (`valid_reading`), so an older valid reading within ``max_age`` counts.

        Args:
            key: Measurement key.
            target_datetime: Datetime the reading is looked up for.
            max_age: Oldest age of the reading relative to ``target_datetime`` (inclusive).

        Returns:
            The reading, or None if there is no valid one in the period.

        Raises:
            KeyError: If ``key`` is not a measurement key.
        """
        self._validate_key(key)
        target = to_datetime(target_datetime)
        latest: Optional[float] = None
        async for record in self.db_iterate_records(
            DatabaseTimestamp.from_datetime(target - max_age),
            self._db_timestamp_after(DatabaseTimestamp.from_datetime(target)),
        ):
            value = valid_reading(record.configured_data.get(key), record.sample_quality.get(key))
            if value is not None:
                latest = value
        return latest

    async def keys_valid_datetimes(
        self, keys: list[str], start_datetime: DateTime, end_datetime: DateTime
    ) -> dict[str, list[DateTime]]:
        """Stamps of the valid readings per key in a period, read in one pass.

        Unlike `key_to_lists`, readings whose sample quality is invalid or unavailable
        do not count (`valid_reading`), as for the energy conversion.

        Args:
            keys: Record keys, e.g. meter reading keys.
            start_datetime: Start of the period (inclusive).
            end_datetime: End of the period (exclusive).

        Returns:
            Ascending stamps per key, empty for a key without valid readings.
        """
        stamps: dict[str, list[DateTime]] = {key: [] for key in keys}
        async for record in self.db_iterate_records(
            DatabaseTimestamp.from_datetime(start_datetime),
            DatabaseTimestamp.from_datetime(end_datetime),
        ):
            for key in self._valid_reading_keys(record, keys):
                stamps[key].append(to_datetime(record.date_time))
        return stamps

    async def keys_first_datetime(self, keys: list[str]) -> dict[str, DateTime]:
        """First stamp with a valid reading per key, in one forward pass.

        Scans forward from the oldest record in windows that double in size and stops
        once every key is found, instead of reading the keys' whole history.

        Args:
            keys: Record keys, e.g. meter reading keys.

        Returns:
            First stamp per key, in the configured timezone like `min_datetime`; keys
            without a valid reading are missing.
        """
        timezone = self.config.general.timezone
        wanted = set(keys)
        firsts: dict[str, DateTime] = {}
        oldest = await self.min_datetime()
        newest = await self.max_datetime()
        if not wanted or oldest is None or newest is None:
            return firsts
        end_of_store = newest.add(seconds=1)
        step_seconds = 86400
        window_start = oldest
        while len(firsts) < len(wanted) and compare_datetimes(window_start, end_of_store).lt:
            window_end = window_start.add(seconds=step_seconds)
            async for record in self.db_iterate_records(
                DatabaseTimestamp.from_datetime(window_start),
                DatabaseTimestamp.from_datetime(window_end),
            ):
                for key in self._valid_reading_keys(record, wanted - firsts.keys()):
                    firsts[key] = to_datetime(record.date_time, in_timezone=timezone)
            window_start = window_end
            step_seconds *= 2
        return firsts

    async def keys_last_datetime(self, keys: list[str]) -> dict[str, DateTime]:
        """Last stamp with a valid reading per key, in one backward pass.

        Scans backward from the newest record in windows that double in size and
        stops once every key is found.

        Args:
            keys: Record keys, e.g. meter reading keys.

        Returns:
            Last stamp per key, in the configured timezone like `max_datetime`; keys
            without a valid reading are missing.
        """
        timezone = self.config.general.timezone
        wanted = set(keys)
        lasts: dict[str, DateTime] = {}
        oldest = await self.min_datetime()
        newest = await self.max_datetime()
        if not wanted or oldest is None or newest is None:
            return lasts
        step_seconds = 86400
        window_end = newest.add(seconds=1)
        while len(lasts) < len(wanted) and compare_datetimes(window_end, oldest).gt:
            window_start = window_end.subtract(seconds=step_seconds)
            # Newest valid reading per key in this window; keys found in a newer
            # window keep their stamp.
            window_lasts: dict[str, DateTime] = {}
            async for record in self.db_iterate_records(
                DatabaseTimestamp.from_datetime(window_start),
                DatabaseTimestamp.from_datetime(window_end),
            ):
                for key in self._valid_reading_keys(record, wanted - lasts.keys()):
                    window_lasts[key] = to_datetime(record.date_time, in_timezone=timezone)
            lasts.update(window_lasts)
            window_end = window_start
            step_seconds *= 2
        return lasts

    async def keys_common_period(self, keys: list[str], consumer: str) -> Optional[MeterPeriod]:
        """Period that every meter in ``keys`` covers with valid readings.

        Outside this period a sum over the meters is not the total they measure.
        Logs why there is none, once per condition until it clears: a meter without
        valid readings (e.g. a mistyped key) and meters that share no period (e.g. a
        replaced meter still configured) are warnings; a single reading so far is an
        info.

        Args:
            keys: Meter reading keys of one group, e.g. the PV production meters.
            consumer: Name used in the log messages and warning topics.

        Returns:
            The common period, or None when a meter has no valid reading or the meters
            share no period.
        """
        keys = list(dict.fromkeys(keys))
        if not keys:
            return None
        firsts = await self.keys_first_datetime(keys)
        silent = [key for key in keys if key not in firsts]
        for key in firsts:
            self._clear_warning(f"meter-silent:{consumer}:{key}")
        if silent:
            self._warn_once(
                [f"meter-silent:{consumer}:{key}" for key in silent],
                f"{consumer}: meter(s) {silent} have no valid readings (check the keys) - "
                "waiting for them.",
            )
            return None
        lasts = await self.keys_last_datetime(keys)
        if any(key not in lasts for key in keys):
            logger.info(f"{consumer}: meter readings changed while reading them - skipping.")
            return None
        first_key = keys[0]
        last_key = keys[0]
        for key in keys[1:]:
            if compare_datetimes(firsts[key], firsts[first_key]).gt:
                first_key = key
            if compare_datetimes(lasts[key], lasts[last_key]).lt:
                last_key = key
        first, last = firsts[first_key], lasts[last_key]
        overlapping = compare_datetimes(first, last).lt
        no_period_topic = f"meter-no-period:{consumer}"
        if not overlapping and first_key != last_key:
            # Two meters that do not report together, e.g. a replaced meter.
            self._warn_once(
                f"{no_period_topic}:{last_key}",
                f"{consumer}: meter '{last_key}' last reported at {last}, before meter "
                f"'{first_key}' started at {first} - the meters share no period.",
            )
            return None
        for key in keys:
            self._clear_warning(f"{no_period_topic}:{key}")
        if not overlapping:
            # One meter with a single reading so far (or readings that changed).
            self._warn_once(
                f"meter-waiting:{consumer}",
                f"{consumer}: the meters {keys} have no period yet ({first}) - waiting.",
                level="INFO",
            )
            return None
        self._clear_warning(f"meter-waiting:{consumer}")
        return MeterPeriod(first=first, last=last, last_key=last_key)

    async def estimate_battery_capacity(
        self, battery_id: str, request: BatteryCapacityRequest
    ) -> BatteryCapacityEstimate:
        """Read signed DC samples without mutating raw data or the active capacity."""
        batteries = [
            b for b in (self.config.devices.batteries or {}).values() if b.device_id == battery_id
        ]
        if len(batteries) != 1:
            raise ValueError("Require exactly one configured battery with this device_id.")
        battery = batteries[0]
        settings = battery.capacity_estimation
        if settings is None:
            raise ValueError("Configure devices.batteries[device_id].capacity_estimation first.")
        if request.end.timestamp() - request.start.timestamp() > settings.max_duration_hours * 3600:
            raise ValueError("Requested period exceeds capacity_estimation.max_duration_hours.")
        channel = self._energy_channel(settings.power_key)
        if channel.quantity != "power":
            raise ValueError("Capacity estimation requires a battery DC power channel.")
        context = channel.max_gap_seconds
        if context is None:
            raise ValueError("Capacity estimation requires a bounded power channel gap.")
        samples: list[tuple[datetime, Optional[float], SampleQuality]] = []
        async for record in self.db_iterate_records(
            DatabaseTimestamp.from_datetime(
                to_datetime(request.start) - timedelta(seconds=context)
            ),
            DatabaseTimestamp.from_datetime(
                to_datetime(request.end) + timedelta(seconds=context, microseconds=1)
            ),
        ):
            if record.date_time is not None and record.has_sample(settings.power_key):
                samples.append(
                    (
                        record.date_time,
                        record.configured_data[settings.power_key],
                        record.sample_quality.get(settings.power_key, SampleQuality()),
                    )
                )
                if len(samples) > 250000:
                    raise ValueError("More than 250000 power samples; request a shorter period.")
        # Raises a BatteryResolutionError (a ValueError) naming the battery if
        # its profile cannot be resolved.
        parameters = battery.resolve_operating_parameters()
        return estimate_capacity(
            request,
            settings,
            channel,
            samples,
            battery_id=battery.device_id,
            capacity_wh=parameters.capacity_wh,
            charging_efficiency=parameters.charging_efficiency,
            discharging_efficiency=parameters.discharging_efficiency,
        )

    async def load_total_kwh(
        self,
        start_datetime: Optional[DateTime] = None,
        end_datetime: Optional[DateTime] = None,
        interval: Optional[Duration] = None,
    ) -> NDArray[Shape["*"], float]:
        """Total load energy per interval from the configured load meters.

        Each meter is converted with `meter_energy_kwh`: the cumulative reading is
        interpolated at the interval boundaries, and an interval a meter does not
        fully cover is unknown (NaN), never zero load.

        Args:
            start_datetime (datetime, optional): Start of the first interval. Defaults
                to the first measurement.
            end_datetime (datetime, optional): End of the period (exclusive). Defaults to
                just after the last measurement.
            interval (duration, optional): The fixed time interval. Defaults to 1 hour.

        Returns:
            np.ndarray: Total load energy [kWh] per interval; NaN where any load meter
                lacks full coverage or no load meter is configured.

        Raises:
            ValueError: If the period cannot be determined or is invalid.
        """
        if interval is None:
            interval = to_duration("1 hour")
        if len(self) < 1 and (start_datetime is None or end_datetime is None):
            # No data and no period: nothing to report.
            return np.zeros(0)
        if start_datetime is None:
            start_datetime = await self.min_datetime()
        if end_datetime is None:
            end_datetime = await self.max_datetime()
            if end_datetime:
                end_datetime = end_datetime.add(seconds=1)
        if start_datetime is None or end_datetime is None:
            raise ValueError("Start and end datetimes are required for energy calculation")
        size = self._interval_count(start_datetime, end_datetime, interval)
        if size == 0:
            return np.zeros(0)
        load_keys = self.config.measurement.load_emr_keys or []
        if not load_keys:
            return np.full(size, np.nan)

        load_total_kwh_array = np.zeros(size)
        meters_kwh = await self.meter_energy_kwh(load_keys, start_datetime, end_datetime, interval)
        for key, meter_kwh in meters_kwh.items():
            if np.isnan(meter_kwh).all():
                message = (
                    f"Load meter '{key}' gives no usable energy for {start_datetime} .. "
                    f"{end_datetime} (no readings, resets or gaps longer than its gap "
                    "limit, measurement.emr_max_gap_seconds or its channel's "
                    "max_gap_seconds): the total load of this period is unknown."
                )
                self._warn_once(f"meter-unusable:{key}", message)
            else:
                self._clear_warning(f"meter-unusable:{key}")
            load_total_kwh_array += meter_kwh
        logger.debug(f"Total load calculation: {load_total_kwh_array}")
        return load_total_kwh_array

    # ----------------------- Measurement Database Protocol ---------------------

    def db_namespace(self) -> str:
        return "Measurement"

    def db_compact_tiers(self) -> list[tuple[Duration, Duration]]:
        """Measurements are never compacted; the raw readings are kept as stored.

        The generic compaction resamples every key to the mean of each bucket and fills
        empty buckets by time interpolation. For measurements that invents and shifts
        values:

        - a meter outage longer than its gap limit, which has no energy value, becomes
          interpolated energy marked as complete;
        - a cumulative meter's bucket mean is stored at the bucket start, half a bucket
          too early, which moves energy across the compaction cutoff;
        - ``interval_energy`` channels are averaged while their ``interval_seconds``
          stays, so energy and coverage shrink;
        - ``sample_quality`` is dropped, so invalid or unavailable readings are averaged
          in as valid ones.

        The thermal state estimation also needs the raw readings: it walks up to a week of
        room history (``state_history_hours``, at most 168 h) in one-minute steps and holds
        a reading for a few minutes only.

        Returns:
            An empty list: no compaction tiers.
        """
        return []

    def db_keep_datetime(self) -> Optional[DateTime]:
        """Earliest datetime from which database records should be retained.

        Used when removing old records from database to free space.

        Returns:
            Datetime or None if `measurement.historic_hours` sets no limit.
        """
        historic_hours = self.config.measurement.historic_hours
        if historic_hours is None:
            return None
        return to_datetime().subtract(hours=historic_hours)

    async def save(self, *, only_if_changed: bool = False) -> bool:
        """Save the measurements to persistent storage.

        Args:
            only_if_changed: Allow periodic saves to reuse a current measurement file.

        Returns:
            True in case the measurements were saved, False otherwise.
        """
        # Use db storage if available
        saved_to_db = await DataSequence.save(self)
        if saved_to_db or self.db_enabled:
            # Nothing to write is no failure. A file besides the database would become outdated
            # and restore deleted measurements when the database is empty.
            return True
        measurement_file_path = self._measurement_file_path()
        if measurement_file_path is None:
            return False
        # One save at a time: two writers of the temporary file would damage each other's file,
        # and an older snapshot could replace a newer one.
        async with self._file_save_lock:
            # Write a new file first: a failed write must not damage the previous snapshot.
            temporary_path = measurement_file_path.with_suffix(".json.tmp")
            try:
                # Look the file up before the snapshot: the records can change during this
                # await, and the snapshot has to describe the payload that is written.
                signature = (
                    await asyncio.to_thread(_file_signature, measurement_file_path)
                    if only_if_changed
                    else None
                )
                # Records are mutable even outside the sequence methods. Capture their
                # values before the write, without formatting every timestamp or keeping
                # a second copy of the indented file. Dates themselves are immutable.
                dates = tuple(record.date_time for record in self.records)
                snapshot = (
                    measurement_file_path,
                    self.record_keys,
                    # Match PydanticBaseModel.model_dump_json for arbitrary channel
                    # values such as NumPy scalars that need the str fallback.
                    json.dumps(
                        [record.configured_data for record in self.records],
                        default=str,
                        separators=(",", ":"),
                    ),
                    to_json([record.sample_quality for record in self.records]),
                )
                # Equal instants can have different offsets in the file.
                previous_dates = getattr(self, "_saved_dates", ())
                if (
                    signature is not None
                    and signature == getattr(self, "_saved_signature", None)
                    and snapshot == getattr(self, "_saved_snapshot", None)
                    and len(dates) == len(previous_dates)
                    and all(a is b for a, b in zip(dates, previous_dates))
                ):
                    return True

                # Serialize on the event loop, where the records change; write in a worker
                # thread, so a slow disk does not stop the REST API meanwhile.
                payload = self.model_dump_json(indent=4)
                write = asyncio.ensure_future(
                    asyncio.to_thread(
                        _write_replacing, temporary_path, measurement_file_path, payload
                    )
                )
                try:
                    self._saved_signature = await asyncio.shield(write)
                    self._saved_snapshot = snapshot
                    self._saved_dates = dates
                except asyncio.CancelledError:
                    # The thread cannot be stopped: hold the lock until it has written, so a
                    # next save does not write the temporary file at the same time.
                    await asyncio.wait({write})
                    if not write.cancelled():
                        write.exception()  # Retrieved: the cancellation is what is raised.
                    raise
            except Exception:
                logger.exception("Cannot save measurements")
                temporary_path.unlink(missing_ok=True)
                return False
            return True

    @property
    def _file_save_lock(self) -> asyncio.Lock:
        """Lock of the measurement file save; created on first use."""
        try:
            return object.__getattribute__(self, "_file_save_lock_instance")
        except AttributeError:
            lock = asyncio.Lock()
            object.__setattr__(self, "_file_save_lock_instance", lock)
            return lock

    async def load(self) -> bool:
        """Load measurements from persistent storage.

        A measurement file that cannot be read is kept under another name, as the next save
        replaces the file.

        Returns:
            True in case the measurements were loaded, False otherwise.
        """
        # Use db storage if available
        loaded_from_db = await DataSequence.load(self)
        if not loaded_from_db:
            measurement_file_path = self._measurement_file_path()
            if measurement_file_path is None:
                return False
            if not measurement_file_path.exists():
                return False
            try:
                # Measurement is a singleton; validating another Measurement
                # returns this instance instead of restoring serialized records.
                payload = json.loads(measurement_file_path.read_text(encoding="utf-8"))
                # Validate the complete file before modifying the live records.
                records = [
                    MeasurementDataRecord.model_validate(data)
                    for data in payload.get("records", [])
                ]
                for record in records:
                    await self.insert_by_datetime(record)
            except Exception:
                invalid_path = measurement_file_path.with_name(
                    f"{measurement_file_path.name}.invalid-"
                    f"{to_datetime(as_string='YYYYMMDDTHHmmss', in_timezone='UTC')}"
                )
                logger.exception(f"Cannot load measurements, keeping the file as '{invalid_path}'")
                try:
                    measurement_file_path.replace(invalid_path)
                except OSError:
                    logger.exception(f"Cannot rename '{measurement_file_path}'")
                return False
        return True
