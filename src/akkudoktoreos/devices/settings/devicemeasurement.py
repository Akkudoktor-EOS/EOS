"""Reading device measurements for the device settings.

Measurement access is asynchronous (``Measurement.latest_reading``), so it is
kept out of the device settings models and out of the parameter resolution.
``get_measured_value`` is the only place where device settings talk to the
measurement subsystem; the device specific modules (e.g. ``batterymeasurement``,
``invertermeasurement``) turn the measured values into operating points.
"""

from typing import Optional

from loguru import logger

from akkudoktoreos.utils.datetimeutil import DateTime, to_duration

# Maximum age of a measurement that is still taken as "current".
DEVICE_MEASUREMENT_MAX_AGE: str = "1 hour"


async def get_measured_value(key: str, target_datetime: DateTime) -> Optional[float]:
    """Return the latest valid measured value for a measurement key up to a datetime.

    Args:
        key: Measurement key.
        target_datetime: Datetime the value is looked up for.

    Returns:
        The latest valid reading that is at most DEVICE_MEASUREMENT_MAX_AGE older than
        target_datetime and not newer, or None if there is no such reading or the
        measurement cannot be queried.
    """
    try:
        from akkudoktoreos.core.coreabc import get_measurement

        return await get_measurement().latest_reading(
            key=key,
            target_datetime=target_datetime,
            max_age=to_duration(DEVICE_MEASUREMENT_MAX_AGE),
        )
    except Exception as exc:  # a missing measurement falls back to the defaults
        logger.warning(f"Device measurement '{key}' not available: {exc}")
        return None
