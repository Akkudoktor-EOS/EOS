"""Abstract and base classes for predictions.

This module provides classes for managing and processing prediction data in a flexible, configurable manner.
It includes classes to handle configurations, record structures, sequences, and containers for prediction data,
enabling efficient storage, retrieval, and manipulation of prediction records.

This module is designed for use in predictive modeling workflows, facilitating the organization, serialization,
and manipulation of configuration and prediction data in a clear, scalable, and structured manner.
"""

import hashlib
import json
from asyncio import CancelledError, get_running_loop, shield
from contextvars import copy_context
from functools import partial
from typing import Any, Callable, Generic, List, Optional, TypeVar

import numpy as np
import pandas as pd
from loguru import logger
from pydantic import Field, computed_field
from pydantic_core import to_jsonable_python

from akkudoktoreos.core.cache import Param, RetType, cache_in_file
from akkudoktoreos.core.coreabc import MeasurementMixin
from akkudoktoreos.core.dataabc import (
    DataABC,
    DataContainer,
    DataImportProvider,
    DataProvider,
    DataRecord,
    DataRecordT,
    DataSequence,
)
from akkudoktoreos.optimization.forecast import validity_seconds
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    Duration,
    to_datetime,
    to_duration,
)

# Default for how long a provider response stays cached, and the shortest time between
# two requests caused by settings changes (see `cache_request`).
REQUEST_CACHE_TTL = "1 hour"


def request_config_context(*config_paths: str) -> Callable[..., str]:
    """Build a cache key context from the settings a provider request is built from.

    The returned function takes the provider (``self`` of the cached method) and returns
    the MD5 digest of the values at ``config_paths`` (``'/'``-separated, as for
    ``get_nested_value``). The digest is kept until the settings change
    (``ConfigEOS.settings_generation()``).

    Args:
        *config_paths: The settings the request reads, e.g. ``"general/latitude"``.

    Returns:
        The key context function for ``cache_in_file(key_context=...)``.
    """
    if not config_paths:
        raise ValueError("A request cache context needs at least one configuration path.")
    paths = tuple(config_paths)
    # (config id, settings generation, digest) of the last result.
    last: list[Optional[tuple[int, int, str]]] = [None]

    def context(provider: Any, *args: Any, **kwargs: Any) -> str:
        config = provider.config
        generation = config.settings_generation()
        cached = last[0]
        if cached is not None and cached[0] == id(config) and cached[1] == generation:
            return cached[2]
        values = {path: to_jsonable_python(config.get_nested_value(path)) for path in paths}
        text = json.dumps(values, sort_keys=True, default=str)
        digest = hashlib.md5(text.encode("utf-8"), usedforsecurity=False).hexdigest()
        last[0] = (id(config), generation, digest)
        return digest

    context.config_paths = paths  # type: ignore[attr-defined]
    return context


def cache_request(
    *config_paths: str,
    **cache_kwargs: Any,
) -> Callable[[Callable[Param, RetType]], Callable[Param, RetType]]:
    """Cache a provider request in a file, keyed on the settings it is built from (#1559).

    Provider request methods read their parameters (location, planes, tokens, past days)
    from the configuration, not from their arguments. The values at ``config_paths`` are
    part of the cache key, so a change of them requests new data instead of reusing the
    response for the previous settings. Other settings changes leave the cache alone.
    The provider itself is not part of the key: it holds the forecast records, which change
    with every update.

    To protect the provider rate limits, settings changes lead to at most one extra request
    per ``with_ttl``: a further change within that time keeps the cached response until
    then (``cache_in_file(key_context_hold=...)``). A forced update applies it at once.

    Example:
        .. code-block:: python

            @cache_request("general/latitude", "general/longitude")
            def _request_forecast(self) -> dict: ...

            # A provider with a stricter rate limit: cache and hold for 3 hours.
            @cache_request("pvforecast/planes", with_ttl="3 hours")
            def _request_forecast(self) -> dict: ...

    Args:
        *config_paths: Every setting the request reads, as ``'/'``-separated paths.
            They build the ``key_context``.
        **cache_kwargs: Passed on to ``cache_in_file``. ``with_ttl`` defaults to
            ``REQUEST_CACHE_TTL``, and ``key_context_hold`` defaults to ``with_ttl``.

    Returns:
        The ``cache_in_file`` decorator.
    """
    if "key_context" in cache_kwargs:
        raise TypeError("cache_request builds the key_context from the config_paths.")
    with_ttl = cache_kwargs.pop("with_ttl", None)
    if with_ttl is None:
        with_ttl = REQUEST_CACHE_TTL
    key_context_hold = cache_kwargs.pop("key_context_hold", with_ttl)
    ignore_params = ["self", *(cache_kwargs.pop("ignore_params", None) or [])]
    return cache_in_file(
        with_ttl=with_ttl,
        key_context=request_config_context(*config_paths),
        key_context_hold=key_context_hold,
        ignore_params=ignore_params,
        **cache_kwargs,
    )


class PredictionABC(DataABC, MeasurementMixin):
    """Base class for handling prediction data.

    Enables access to EOS configuration data (attribute `config`) and EOS measurement data
    (attribute `measurement`).
    """

    pass


class PredictionRecord(DataRecord):
    """Base class for prediction records, enabling dynamic access to fields defined in derived classes.

    Fields can be accessed and mutated both using dictionary-style access (`record['field_name']`)
    and attribute-style access (`record.field_name`).

    Attributes:
        date_time (Optional[AwareDatetime]): Aware datetime indicating when the prediction record applies.

    Configurations:
        - Allows mutation after creation.
        - Supports non-standard data types like `datetime`.
    """

    pass


PredictionRecordT = TypeVar("PredictionRecordT", bound=PredictionRecord)


class PredictionSequence(DataSequence[PredictionRecordT], Generic[PredictionRecordT]):
    """A managed sequence of PredictionRecord instances with list-like behavior.

    The PredictionSequence class provides an ordered, mutable collection of PredictionRecord
    instances, allowing list-style access for adding, deleting, and retrieving records. It also
    supports advanced data operations such as JSON serialization, conversion to Pandas Series,
    and sorting by timestamp.

    Attributes:
        records (List[PredictionRecord]): A list of PredictionRecord instances representing
                                          individual prediction data points.
        record_keys (Optional[List[str]]): A list of field names (keys) expected in each
                                           PredictionRecord.

    Note:
        Derived classes have to provide their own records field with correct record type set.

    Usage:
        .. code-block:: python

            # Example of creating, adding, and using PredictionSequence
            class DerivedSequence(PredictionSquence):
                records: List[DerivedPredictionRecord] = Field(default_factory=list, json_schema_extra={ "description": "List of prediction records" })

            seq = DerivedSequence()
            seq.insert(DerivedPredictionRecord(date_time=datetime.now(), temperature=72))
            seq.insert(DerivedPredictionRecord(date_time=datetime.now(), temperature=75))

            # Convert to JSON and back
            json_data = seq.to_json()
            new_seq = DerivedSequence.from_json(json_data)

            # Convert to Pandas Series
            series = seq.key_to_series('temperature')

    """

    # To be overloaded by derived classes.
    records: List[PredictionRecordT] = Field(
        default_factory=list, json_schema_extra={"description": "List of prediction records"}
    )


class PredictionStartEndKeepMixin(PredictionABC):
    """A mixin to manage start, end, and historical retention datetimes for prediction data.

    The starting datetime for prediction data generation is provided by the energy management
    system. Predictions cannot be computed if this value is `None`.
    """

    def historic_hours_min(self) -> int:
        """Return the minimum historic prediction hours for specific data.

        To be implemented by derived classes if default 0 is not appropriate.
        """
        return 0

    # Computed field for end_datetime and keep_datetime
    @computed_field  # type: ignore[prop-decorator]
    @property
    def end_datetime(self) -> Optional[DateTime]:
        """Compute the end datetime based on the `start_datetime` and `hours`.

        Ajusts the calculated end time if DST transitions occur within the prediction window.

        Returns:
            Optional[DateTime]: The calculated end datetime, or `None` if inputs are missing.
        """
        if self.ems_start_datetime and self.config.prediction.hours:
            end_datetime = self.ems_start_datetime + to_duration(
                f"{self.config.prediction.hours} hours"
            )
            dst_change = end_datetime.offset_hours - self.ems_start_datetime.offset_hours
            logger.debug(
                f"Pre: {self.ems_start_datetime}..{end_datetime}: DST change: {dst_change}"
            )
            if dst_change < 0:
                end_datetime = end_datetime + to_duration(f"{abs(int(dst_change))} hours")
            elif dst_change > 0:
                end_datetime = end_datetime - to_duration(f"{abs(int(dst_change))} hours")
            logger.debug(
                f"Pst: {self.ems_start_datetime}..{end_datetime}: DST change: {dst_change}"
            )
            return end_datetime
        return None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def keep_datetime(self) -> Optional[DateTime]:
        """Compute the keep datetime for historical data retention.

        Returns:
            Optional[DateTime]: The calculated retention cutoff datetime, or `None` if inputs are missing.
        """
        if self.ems_start_datetime is None:
            return None
        historic_hours = self.historic_hours_min()
        if (
            self.config.prediction.historic_hours
            and self.config.prediction.historic_hours > historic_hours
        ):
            historic_hours = int(self.config.prediction.historic_hours)
        return self.ems_start_datetime - to_duration(f"{historic_hours} hours")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_hours(self) -> Optional[int]:
        """Compute the hours from `start_datetime` to `end_datetime`.

        Returns:
            Optional[pendulum.period]: The duration hours, or `None` if either datetime is unavailable.
        """
        end_dt = self.end_datetime
        if end_dt is None:
            return None
        duration = end_dt - self.ems_start_datetime
        return int(duration.total_hours())

    @computed_field  # type: ignore[prop-decorator]
    @property
    def keep_hours(self) -> Optional[int]:
        """Compute the hours from `keep_datetime` to `start_datetime`.

        Returns:
            Optional[pendulum.period]: The duration hours, or `None` if either datetime is unavailable.
        """
        keep_dt = self.keep_datetime
        if keep_dt is None:
            return None
        duration = self.ems_start_datetime - keep_dt
        return int(duration.total_hours())


class PredictionProvider(
    PredictionStartEndKeepMixin, DataProvider[DataRecordT], Generic[DataRecordT]
):
    """Abstract base class for prediction providers with singleton thread-safety and configurable prediction parameters.

    This class serves as a base for managing prediction data, providing an interface for derived
    classes to maintain a single instance across threads. It offers attributes for managing
    prediction and historical data retention.

    Note:
        Derived classes have to provide their own records field with correct record type set.
    """

    # Cached requests can accept force_update in addition to the declared arguments.
    async def _run_request[T](self, request: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Run a blocking provider request in a worker thread.

        Keeps the event loop, and with it the REST server, responsive while the provider
        waits for the network. The request must not access the records. On cancellation
        the caller is released only after the request has finished: the thread cannot be
        interrupted and still writes the cache and the provider metadata.

        Args:
            request: Blocking function, usually ``self._request_forecast``.
            *args: Positional arguments of the function.
            **kwargs: Keyword arguments of the function.

        Returns:
            The result of the function.
        """
        call = partial(request, *args, **kwargs)
        worker = get_running_loop().run_in_executor(None, copy_context().run, call)
        try:
            return await shield(worker)
        except CancelledError:
            while not worker.done():
                try:
                    await shield(worker)
                except CancelledError:
                    continue
                except Exception:
                    break
            if not worker.cancelled():
                worker.exception()
            raise

    def db_keep_datetime(self) -> Optional[DateTime]:
        """Earliest datetime from which database records should be retained.

        Used when removing old records from database to free space.

        Subclasses may override this method to provide a domain-specific default.

        Returns:
            Datetime or None.
        """
        return self.keep_datetime

    def db_initial_time_window(self) -> Optional[Duration]:
        """Return the initial time window used for database loading.

        This window defines the initial symmetric time span around a target datetime
        that should be loaded from the database when no explicit search time window
        is specified. It serves as a loading hint and may be expanded by the caller
        if no records are found within the initial range.

        Subclasses may override this method to provide a domain-specific default.

        Returns:
            The initial loading time window as a Duration, or ``None`` to indicate
            that no initial window constraint should be applied.
        """
        hours = max(
            self.config.prediction.hours or 0, self.config.prediction.historic_hours or 0, 24
        )
        return to_duration(hours * 3600)

    async def update_data(
        self,
        force_enable: Optional[bool] = False,
        force_update: Optional[bool] = False,
    ) -> None:
        """Update prediction parameters and call the custom update function.

        Updates the configuration, deletes outdated records, and performs the custom update logic.

        Args:
            force_enable (bool, optional): If True, forces the update even if the provider is disabled.
            force_update (bool, optional): If True, forces the provider to update the data even if still cached.
        """
        # Check after configuration is updated.
        if not force_enable and not self.enabled():
            return

        # Delete outdated records before updating
        await self.delete_by_datetime(end_datetime=self.keep_datetime)

        # Call the custom update logic
        await self._update_data(force_update=force_update)


class PredictionImportProvider(
    PredictionProvider[DataRecordT], DataImportProvider[DataRecordT], Generic[DataRecordT]
):
    """Abstract base class for prediction providers that import prediction data.

    This class is designed to handle prediction data provided in the form of a key-value dictionary.

    - **Keys**: Represent identifiers from the record keys of a specific prediction.
    - **Values**: Are lists of prediction values starting at a specified `start_datetime`, where
        each value corresponds to a subsequent time interval (e.g., hourly).

    Subclasses must implement the logic for managing prediction data based on the imported records.
    """

    async def _drop_covered_values(
        self, key: str, start_datetimes: list[DateTime], interval: Duration
    ) -> None:
        """Remove the stored values that the imported values cover when the forecast is read.

        How long a value is valid follows from the timestamps around it (``validity_seconds``). A
        few hourly values between quarter-hour ones, for example, are valid for a quarter of an
        hour only. Stored values that are valid beyond that stay, otherwise the forecast had a gap.

        Values that stay can also shorten the validity of the imported ones, for example hourly
        values from a quarter past between those at the full hour. All stored values within the
        imported intervals are removed if the gaps do not add up to more time then. That counts from
        the current hour on, or from the first imported value on if the import ends an hour or more
        before it.

        Args:
            key: Key of the imported values.
            start_datetimes: Timestamps of the imported values, ascending.
            interval: Longest time a value covers.
        """
        if not start_datetimes:
            return
        # The first read without bounds may load a window around the current time only from the
        # database. After a read of the imported range it loads everything.
        await self.key_to_raw_series(key, start_datetimes[0], start_datetimes[-1].add(hours=1))
        series = await self.key_to_raw_series(key, dropna=False)
        record_stamps = pd.to_datetime(series.index, utc=True).as_unit("ns").asi8 / 1e9
        # Like the reader, but also text such as the type of precipitation.
        stored = record_stamps[(series.notna() & ~series.isin([np.inf, -np.inf])).to_numpy(bool)]
        starts = np.array([start.timestamp() for start in start_datetimes])
        record_stamps = np.union1d(record_stamps, starts)

        # Imported value before each stored one. -1 is none, its offset is not in the interval.
        position = np.searchsorted(starts, stored, "right") - 1
        offset = np.where(position < 0, np.inf, stored - starts[position])
        inside = (offset > 0) & (offset < interval.total_seconds())
        dropped = inside

        # End of each stored value if nothing is removed, relative to that imported value.
        stamps = np.union1d(stored, starts)
        ends = stamps + validity_seconds(stamps, record_stamps)
        ends[:-1] = np.minimum(ends[:-1], stamps[1:])
        end_offset = offset + ends[np.searchsorted(stamps, stored)] - stored
        while dropped.any():
            stamps = np.union1d(stored[~dropped], starts)
            validity = validity_seconds(stamps, record_stamps)[np.searchsorted(stamps, starts)]
            # The tolerance covers the float rounding of timestamps with a fraction of a second.
            covered = dropped & (end_offset <= validity[position] + 1e-3)
            if (covered == dropped).all():
                break
            # A value that stays shortens the validity of the imported one before it.
            dropped = covered

        # A gap between now and the first imported value is in the forecast, too. What is before the
        # current hour does not count: fewer gaps there do not make up for one ahead. The hour,
        # because the optimization starts at the beginning of a slot of up to an hour. Stored values
        # are valid for up to an hour, so removing them can leave a gap that long after the import.
        hour = to_datetime().start_of("hour").timestamp()
        reaches_forecast = hour < starts[-1] + interval.total_seconds() + 3600
        counted_from = hour if reaches_forecast else starts[0]

        def covered_seconds(removed: np.ndarray) -> float:
            stamps = np.union1d(stored[~removed], starts)
            validity = validity_seconds(stamps, record_stamps)
            validity[:-1] = np.minimum(validity[:-1], np.diff(stamps))
            return float(np.clip(stamps + validity - counted_from, 0, validity).sum())

        # The imported values win a tie. The tolerance is the same as above.
        if covered_seconds(inside) >= covered_seconds(dropped) - 1e-3:
            dropped = inside
        for stamp in stored[dropped]:
            date_time = to_datetime(float(stamp), in_timezone="UTC")
            await self.key_delete_by_datetime(key, date_time, date_time.add(seconds=1))


PredictionProviderT = TypeVar("PredictionProviderT", bound=PredictionProvider)


class PredictionContainer(
    PredictionStartEndKeepMixin, DataContainer[PredictionProviderT], Generic[PredictionProviderT]
):
    """A container for managing multiple PredictionProvider instances.

    This class enables access to data from multiple prediction providers, supporting retrieval and
    aggregation of their data as Pandas Series objects. It acts as a dictionary-like structure
    where each key represents a specific data field, and the value is a Pandas Series containing
    combined data from all PredictionProvider instances for that key.

    Note:
        Derived classes have to provide their own providers field with correct provider type set.
    """

    # To be overloaded by derived classes.
    providers: List[PredictionProviderT] = Field(
        default_factory=list, json_schema_extra={"description": "List of prediction providers"}
    )
