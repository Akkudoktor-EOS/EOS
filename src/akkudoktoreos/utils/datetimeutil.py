"""Utility module for date, time, and timezone handling.

This module provides a unified interface for working with dates, times, durations, and timezones.
It leverages the `pendulum` library to simplify conversions between string representations,
native `datetime`/`date`/`timedelta` types, Unix timestamps, and timezone-aware types.

Features:
---------
- Parse and normalize various date or timestamp formats into a `pendulum.DateTime`.
- Convert durations from strings or numerics into `pendulum.Duration`.
- Infer timezone from UTC offset or geolocation.
- Support for custom output formats (ISO 8601, UTC normalized, or user-specified formats).
- Makes pendulum types usable in pydantic models using `pydantic_extra_types.pe ndulum_dt`
  and the `Time` class.

Types:
------
- `Time`: Pendulum's time type with timezone awareness.
- `DateTime`: Pendulum's timezone-aware datetime type.
- `Date`: Pendulum's date type.
- `Duration`: Pendulum's representation of a time delta.

Functions:
----------
- `to_time`: Convert diverse time inputs into a `Time` or formatted string.
- `to_datetime`: Convert diverse date/time inputs into a `DateTime` or formatted string.
- `to_wall_datetime`: Like `to_datetime`, with datetime objects without timezone as wall time.
- `to_duration`: Convert strings or numerics into a `Duration`.
- `to_timezone`: Convert a UTC offset or geographic coordinate into a `Timezone` or its name.

Usage Examples:
---------------
    >>> to_time("15:30:00", in_timezone="Europe/Berlin")
    Time(17, 30, 0, tzinfo=Timezone('Europe/Berlin'))

    >>> to_datetime("2024-10-13T15:30:00Z", in_timezone="Europe/Berlin")
    DateTime(2024, 10, 13, 17, 30, 0, tzinfo=Timezone('Europe/Berlin'))

    >>> to_duration("2 days 5 hours")
    Duration(days=2, hours=5)

    >>> to_timezone(location=(40.7128, -74.0060), as_string=True)
    'America/New_York'

See each function's docstring for detailed argument options and examples.
"""

import datetime
import re
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    List,
    Literal,
    Optional,
    Tuple,
    Union,
    cast,
    overload,
)

import pendulum
from loguru import logger
from pendulum import UTC as UTC
from pendulum.tz.timezone import Timezone
from pydantic import (
    GetCoreSchemaHandler,
)
from pydantic_core import core_schema

if TYPE_CHECKING:
    # The Pydantic adapters validate Pendulum values; arithmetic and factory
    # functions return the base types rather than the validation subclasses.
    from pendulum import Date, DateTime, Duration
else:
    from pydantic_extra_types.pendulum_dt import Date, DateTime, Duration

MAX_DURATION_STRING_LENGTH = 350


class Time(pendulum.Time):
    """A timezone-aware Time class derived from pendulum.Time.

    Provides methods to get hour information for specific timezones
    with local timezone as default.
    Makes Time handled by pydantic.
    """

    def __new__(
        cls,
        *args: Any,
        tzinfo: Optional[Union[datetime.tzinfo, pendulum.Timezone, str]] = None,
        **kwargs: Any,
    ) -> "Time":
        """Create a new Time instance with optional tzinfo parameter.

        Args:
            *args: Positional arguments passed to pendulum.Time
            tzinfo: Optional timezone information - can be:
                   - datetime.tzinfo object
                   - pendulum.Timezone object
                   - string (timezone name like 'UTC', 'Europe/Berlin')
            **kwargs: Keyword arguments passed to pendulum.Time
        """
        # Extract tzinfo from args if one of them is a Time-like object
        for arg in args:
            if isinstance(arg, (pendulum.Time, Time)) and arg.tzinfo:
                tzinfo = tzinfo or arg.tzinfo

        # Check if tzinfo is already in kwargs, use it if our tzinfo param is None
        existing_tzinfo = kwargs.pop("tzinfo", None)
        if tzinfo is None and existing_tzinfo is not None:
            tzinfo = existing_tzinfo

        # Create the base instance without tzinfo (pendulum.Time does not understand),
        # but with pydantic validation
        instance = super().__new__(cls, *args, **kwargs)

        if tzinfo is not None:
            # Convert string timezone names to pendulum timezone
            if isinstance(tzinfo, str):
                tzinfo = pendulum.timezone(tzinfo)
            # Convert datetime.tzinfo to pendulum timezone if needed
            elif not isinstance(tzinfo, (pendulum.Timezone, pendulum.FixedTimezone)):
                # For standard datetime tzinfo, we need to handle conversion
                # This is a simplified approach - you might need more sophisticated handling
                tzinfo = pendulum.timezone(str(tzinfo))

            # Use pendulum.Time.replace() directly to avoid recursive pydantic validation
            pend_instance = pendulum.Time(*args, **kwargs)
            pend_instance = pend_instance.replace(tzinfo=tzinfo)
            # Create Time instance from pendulum Time instance to avoid recursive pydantic validation
            instance = cls._create_from_pendulum_time(pend_instance)

        return instance

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: type, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_after_validator_function(
            cls._validate,
            core_schema.any_schema(),  # Accept any input, let _validate handle the logic
            serialization=core_schema.plain_serializer_function_ser_schema(
                cls._serialize,
                return_schema=core_schema.str_schema(),
            ),
        )

    @classmethod
    def _validate(cls, value: Any) -> "Time":
        """Validate input value and convert to Time instance using to_time function."""
        if isinstance(value, cls):
            return value

        # Handle None values explicitly
        if value is None:
            raise ValueError("Time value cannot be None")

        try:
            # Use to_time function to convert the value
            time_obj = to_time(value, to_naive=False)

            # If to_time returned a string (shouldn't happen)
            if isinstance(time_obj, str):
                raise ValueError(f"Unexpected string result from to_time: {time_obj}")

            # If it's already our custom Time class, return it
            if isinstance(time_obj, cls):
                return time_obj

            # Convert pendulum.Time to our custom Time class
            if isinstance(time_obj, pendulum.Time):
                # Convert to our custom class without triggering validation
                return cls._create_from_pendulum_time(time_obj)

            raise ValueError(f"Cannot convert {type(time_obj)} to Time")

        except Exception as e:
            raise ValueError(f"Invalid time value: {value}") from e

    @classmethod
    def _create_from_pendulum_time(cls, pend_time: pendulum.Time) -> "Time":
        """Create a Time instance from a pendulum.Time object.

        This bypasses Pydantic validation and ensures proper internal state.
        """
        # Construct a new pendulum.Time instance explicitly
        time_obj = pendulum.Time(
            pend_time.hour,
            pend_time.minute,
            pend_time.second,
            pend_time.microsecond,
        )
        time_obj = time_obj.replace(tzinfo=pend_time.tzinfo)

        # Bypass __init__ and __new__ by directly casting the type
        time_obj.__class__ = cls  # This is safe since Time inherits from pendulum.Time

        return cast(Time, time_obj)

    @classmethod
    def _serialize(cls, value: Optional["Time"]) -> str:
        """Serialize Time instance to string.

        Returns timezone-aware format if timezone info is present,
        otherwise returns naive format.
        """
        if value is None:
            return ""

        tz = value.tzinfo
        if tz is None:
            return value.format("HH:mm:ss.SSSSSS")
        tz_str = str(tz)
        if tz_str in ("UTC", "Etc/UTC"):
            return f"{value.format('HH:mm:ss.SSSSSS')} UTC"
        if re.match(r"[+-]\d{2}:?\d{2}", tz_str):
            return value.format("HH:mm:ss.SSSSSSZZ")
        return f"{value.format('HH:mm:ss.SSSSSS')} {tz_str}"

    def __repr__(self) -> str:
        """Enhanced repr with more detailed information."""
        tz_info = f", tzinfo={self.tzinfo}" if self.tzinfo else ""
        return f"Time({self.hour}, {self.minute}, {self.second}, {self.microsecond}{tz_info})"

    def __str__(self) -> str:
        """String representation for user-friendly display."""
        return self._serialize(self)

    def __eq__(self, other: Any) -> bool:
        """Enhanced equality comparison that handles timezone conversion."""
        if not isinstance(other, (pendulum.Time, Time)):
            return False

        # If both have timezone info, compare in UTC
        if self.tzinfo and other.tzinfo:
            # Convert both to UTC for comparison
            self_utc = self.in_timezone("UTC")
            other_utc = cast(Time, other).in_timezone("UTC")
            return (self_utc.hour, self_utc.minute, self_utc.second, self_utc.microsecond) == (
                other_utc.hour,
                other_utc.minute,
                other_utc.second,
                other_utc.microsecond,
            )

        # If neither has timezone info, compare directly
        if not self.tzinfo and not other.tzinfo:
            return super().__eq__(other)

        # Mixed timezone/naive comparison - only equal if times are exactly the same
        return super().__eq__(other)

    def __hash__(self) -> int:
        """Hash function that considers timezone."""
        if self.tzinfo:
            # Hash based on UTC time
            utc_time = self.in_timezone("UTC")
            return hash(
                (utc_time.hour, utc_time.minute, utc_time.second, utc_time.microsecond, "UTC")
            )
        return hash((self.hour, self.minute, self.second, self.microsecond, None))

    def to_local(self) -> "Time":
        """Convert to local timezone."""
        if not self.tzinfo:
            return self  # Already naive, assume local
        return self.in_timezone(pendulum.local_timezone())

    def to_utc(self) -> "Time":
        """Convert to UTC timezone."""
        return self.in_timezone("UTC")

    def in_timezone(
        self, timezone: Union[str, pendulum.Timezone, pendulum.FixedTimezone]
    ) -> "Time":
        """Convert to specified timezone."""
        if isinstance(timezone, str):
            timezone = pendulum.timezone(timezone)

        if self.is_aware():
            # For timezone conversion, we need a reference date
            # Use today's date as reference
            today = cast(Callable[[datetime.tzinfo | None], pendulum.DateTime], pendulum.today)(
                self.tzinfo
            )
            dt = today.at(self.hour, self.minute, self.second, self.microsecond)
            dt = dt.in_timezone(timezone)  # Convert to target timezone
            t = dt.time()  # Extract naiv time component
            t = t.replace(tzinfo=timezone)  # Add target timezone
            time_obj = self._create_from_pendulum_time(t)
        else:
            # Assume current time is in local timezone
            time_obj = self.replace(tzinfo=pendulum.local_timezone())

        return time_obj

    def is_naive(self) -> bool:
        """Check if time is timezone-naive."""
        return self.tzinfo is None

    def is_aware(self) -> bool:
        """Check if time is timezone-aware."""
        return self.tzinfo is not None

    def replace_timezone(self, tz: Union[str, pendulum.Timezone, None]) -> "Time":
        """Replace timezone without converting the time value."""
        if isinstance(tz, str):
            tz = pendulum.timezone(tz)
        return self.replace(tzinfo=tz)

    def format_user_friendly(
        self, include_seconds: bool = False, include_timezone: Optional[bool] = None
    ) -> str:
        """Format time in a user-friendly way.

        Args:
            include_seconds: Whether to include seconds in the output
            include_timezone: Whether to include timezone info (auto-detected if None)
        """
        if include_timezone is None:
            include_timezone = self.tzinfo is not None

        if include_seconds:
            time_format = "HH:mm:ss"
        else:
            time_format = "HH:mm"

        if include_timezone and self.tzinfo:
            time_format += " ZZ"

        return self.format(time_format)

    @classmethod
    def now(cls, tz: Union[str, pendulum.Timezone, None] = None) -> "Time":
        """Get current time with optional timezone."""
        if tz:
            if isinstance(tz, str):
                tz = pendulum.timezone(tz)
            now = pendulum.now(tz)
        else:
            now = pendulum.now()

        return cls(now.hour, now.minute, now.second, now.microsecond, tzinfo=now.tzinfo)

    @classmethod
    def parse(cls, time_string: str) -> "Time":
        """Parse time string using your enhanced parser."""
        parsed = _parse_time_string(time_string)
        return cls(
            parsed.hour, parsed.minute, parsed.second, parsed.microsecond, tzinfo=parsed.tzinfo
        )


def _parse_time_string(time_str: str, default_date: pendulum.Date | None = None) -> pendulum.Time:
    """Parse various time string formats with comprehensive patterns and timezone support.

    Supports a wide variety of time formats including:

    Basic 24-hour formats:
        - "14:30" - Standard HH:MM format
        - "14:30:45" - HH:MM:SS format
        - "14:30:45.123456" - HH:MM:SS with microseconds
        - "1430" - Compact HHMM format
        - "143045" - Compact HHMMSS format
        - "930" - Short format (9:30)
        - "14" - Hour only
        - "14.5" - Decimal time (14:30)
        - "14h30" - European format with 'h'
        - "14-30" - With dash separator
        - "14 30" - With space separator

    12-hour AM/PM formats:
        - "2:30 PM" - Standard 12-hour with seconds
        - "2:30:45 PM" - 12-hour with seconds
        - "2PM" - Short AM/PM format
        - "11AM" - Short AM/PM format

    Timezone formats:
        - "14:30 UTC" - With UTC timezone
        - "14:30 GMT" - With GMT timezone
        - "2:30 PM EST" - 12-hour with timezone abbreviation
        - "14:30 +05:30" - With offset timezone
        - "14:30 -0800" - With compact offset
        - "930 PST" - Any format can have timezone
        - "14h30 America/New_York" - With full timezone name

    Args:
        time_str: The time string to parse
        default_date: Default date to use when timezone is present (defaults to today)

    Returns:
        pendulum.Time object, optionally with timezone information attached

    Raises:
        ValueError: If the time string cannot be parsed or contains invalid time components
    """
    time_str = time_str.strip()
    original_str = time_str

    # Validate basic format first
    if not time_str:
        raise ValueError("Empty time string")

    # Extract timezone information first
    timezone_info: pendulum.Timezone | pendulum.FixedTimezone | None = None
    time_part = time_str

    # Pattern for timezone at the end: +HH:MM, -HH:MM, +HHMM, -HHMM, UTC, GMT, EST, PST, etc.
    tz_pattern = re.compile(
        r"(.+?)\s*([+-]\d{2}:?\d{2}|UTC[+-]?\d{0,2}:?\d{0,2}|GMT[+-]?\d{0,2}:?\d{0,2}|[A-Z]{3,4}|[A-Za-z_]+/[A-Za-z_]+)$",
        re.IGNORECASE,
    )
    tz_match = tz_pattern.match(time_str)

    if tz_match:
        time_part = tz_match.group(1).strip()
        timezone_str = tz_match.group(2).strip()

        # Parse timezone
        if timezone_str.upper() in ["UTC", "GMT"]:
            timezone_info = pendulum.timezone("UTC")
        elif timezone_str.upper() in ["EST", "EDT"]:
            timezone_info = pendulum.timezone("America/New_York")
        elif timezone_str.upper() in ["CST", "CDT"]:
            timezone_info = pendulum.timezone("America/Chicago")
        elif timezone_str.upper() in ["MST", "MDT"]:
            timezone_info = pendulum.timezone("America/Denver")
        elif timezone_str.upper() in ["PST", "PDT"]:
            timezone_info = pendulum.timezone("America/Los_Angeles")
        elif re.match(r"[A-Za-z_]+/[A-Za-z_]+", timezone_str):
            # Try to parse as a standard timezone name
            try:
                timezone_info = pendulum.timezone(timezone_str)
            except Exception as e:
                raise ValueError(f"Unknown timezone: {timezone_str}: {e}")
        elif re.match(r"[+-]\d{2}:?\d{2}", timezone_str):
            # Handle offset format like +05:30, -08:00, +0530, -0800
            clean_tz = timezone_str.replace(":", "")
            if len(clean_tz) == 5:  # +HHMM or -HHMM
                sign = clean_tz[0]
                hours = int(clean_tz[1:3])
                minutes = int(clean_tz[3:5])
                offset_minutes = hours * 60 + minutes
                if sign == "-":
                    offset_minutes = -offset_minutes
                timezone_info = pendulum.tz.timezone.FixedTimezone(offset_minutes * 60)
        else:
            raise ValueError(f"Unknown timezone: {timezone_str}")

    # Now parse the time part (convert to uppercase for AM/PM matching)
    time_part_upper = time_part.upper()

    # Pattern 1: HH:MM:SS.microseconds format
    pattern1 = re.compile(r"^(\d{1,2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?$")
    match = pattern1.match(time_part_upper)
    if match:
        hour, minute, second = int(match.group(1)), int(match.group(2)), int(match.group(3))
        microsecond = int((match.group(4) or "0").ljust(6, "0")[:6])
        if hour > 23 or minute > 59 or second > 59:
            raise ValueError(f"Invalid time components: {hour}:{minute}:{second}")
        time_obj = pendulum.time(hour, minute, second, microsecond)

        if timezone_info:
            return time_obj.replace(tzinfo=timezone_info)
        return time_obj

    # Pattern 2: HH:MM format
    pattern2 = re.compile(r"^(\d{1,2}):(\d{2})$")
    match = pattern2.match(time_part_upper)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            raise ValueError(f"Invalid time components: {hour}:{minute}")
        time_obj = pendulum.time(hour, minute)

        if timezone_info:
            return time_obj.replace(tzinfo=timezone_info)
        return time_obj

    # Pattern 3: 12-hour format with AM/PM (HH:MM:SS AM/PM or HH:MM AM/PM)
    pattern3 = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)$")
    match = pattern3.match(time_part_upper)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        second = int(match.group(3)) if match.group(3) else 0
        am_pm = match.group(4)

        if hour > 12 or hour < 1 or minute > 59 or second > 59:
            raise ValueError(f"Invalid 12-hour time: {original_str}")

        # Convert to 24-hour format
        if am_pm == "AM":
            if hour == 12:
                hour = 0
        else:  # PM
            if hour != 12:
                hour += 12

        time_obj = pendulum.time(hour, minute, second)

        if timezone_info:
            return time_obj.replace(tzinfo=timezone_info)
        return time_obj

    # Pattern 4: Short AM/PM format (e.g., "2PM", "11AM")
    pattern4 = re.compile(r"^(\d{1,2})\s*(AM|PM)$")
    match = pattern4.match(time_part_upper)
    if match:
        hour = int(match.group(1))
        am_pm = match.group(2)

        if hour > 12 or hour < 1:
            raise ValueError(f"Invalid 12-hour time: {original_str}")

        # Convert to 24-hour format
        if am_pm == "AM":
            if hour == 12:
                hour = 0
        else:  # PM
            if hour != 12:
                hour += 12

        time_obj = pendulum.time(hour, 0)

        if timezone_info:
            return time_obj.replace(tzinfo=timezone_info)
        return time_obj

    # Pattern 5: European format with 'h' (e.g., "14h30", "9h15")
    pattern5 = re.compile(r"^(\d{1,2})H(\d{2})$")
    match = pattern5.match(time_part_upper)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            raise ValueError(f"Invalid time components: {hour}:{minute}")
        time_obj = pendulum.time(hour, minute)

        if timezone_info:
            return time_obj.replace(tzinfo=timezone_info)
        return time_obj

    # Pattern 6: Compact format (HHMM, HHMMSS)
    if time_part_upper.isdigit():
        if len(time_part_upper) == 4:
            hour, minute = int(time_part_upper[:2]), int(time_part_upper[2:])
            if hour > 23 or minute > 59:
                raise ValueError(f"Invalid time components: {hour}:{minute}")
            time_obj = pendulum.time(hour, minute)

            if timezone_info:
                return time_obj.replace(tzinfo=timezone_info)
            return time_obj
        elif len(time_part_upper) == 6:
            hour, minute, second = (
                int(time_part_upper[:2]),
                int(time_part_upper[2:4]),
                int(time_part_upper[4:6]),
            )
            if hour > 23 or minute > 59 or second > 59:
                raise ValueError(f"Invalid time components: {hour}:{minute}:{second}")
            time_obj = pendulum.time(hour, minute, second)

            if timezone_info:
                return time_obj.replace(tzinfo=timezone_info)
            return time_obj
        elif len(time_part_upper) == 3:
            # Handle formats like "930" as 9:30
            hour, minute = int(time_part_upper[0]), int(time_part_upper[1:])
            if hour > 23 or minute > 59:
                raise ValueError(f"Invalid time components: {hour}:{minute}")
            time_obj = pendulum.time(hour, minute)

            if timezone_info:
                return time_obj.replace(tzinfo=timezone_info)
            return time_obj
        elif len(time_part_upper) == 1 or len(time_part_upper) == 2:
            # Handle single/double digit hours
            hour = int(time_part_upper)
            if hour > 23:
                raise ValueError(f"Invalid hour: {hour}")
            time_obj = pendulum.time(hour, 0)

            if timezone_info:
                return time_obj.replace(tzinfo=timezone_info)
            return time_obj

    # Pattern 7: Decimal time (e.g., "14.5" as 14:30)
    try:
        if "." in time_part and time_part.replace(".", "").isdigit():
            float_val = float(time_part)
            if float_val < 0 or float_val >= 24:
                raise ValueError(f"Hour must be between 0 and 23.999..., got {float_val}")
            hour = int(float_val)
            minutes = int((float_val - hour) * 60)
            seconds = int(((float_val - hour) * 60 - minutes) * 60)
            time_obj = pendulum.time(hour, minutes, seconds)

            if timezone_info:
                return time_obj.replace(tzinfo=timezone_info)
            return time_obj
    except ValueError:
        pass

    # Pattern 8: Handle various separators (but be careful with dots)
    separators = ["-", " "]  # Removed '.' to avoid conflict with decimal times
    for sep in separators:
        if sep in time_part:
            parts = time_part.split(sep)
            if len(parts) >= 2 and all(part.isdigit() for part in parts[:3]):
                hour = int(parts[0])
                minute = int(parts[1])
                second = int(parts[2]) if len(parts) > 2 else 0
                if hour > 23 or minute > 59 or second > 59:
                    raise ValueError(f"Invalid time components: {hour}:{minute}:{second}")
                time_obj = pendulum.time(hour, minute, second)

                if timezone_info:
                    return time_obj.replace(tzinfo=timezone_info)
                return time_obj

    raise ValueError(f"Unable to parse time string: '{original_str}'")


TimeLike = Union[
    str,
    int,
    float,
    Tuple[int, ...],
    Time,
    datetime.time,
    datetime.datetime,
    pendulum.Time,
    DateTime,
]


# Overload 1: Returns Time
@overload
def to_time(
    value: TimeLike,
    in_timezone: Union[str, pendulum.tz.Timezone, None] = ...,
    to_naive: bool = ...,
    as_string: Literal[False, None] = ...,
) -> Time: ...


# Overload 2: Returns str
@overload
def to_time(
    value: TimeLike,
    in_timezone: Union[str, pendulum.tz.Timezone, None] = ...,
    to_naive: bool = ...,
    as_string: Union[str, Literal[True]] = ...,
) -> str: ...


# Implementation that satisfies both
def to_time(
    value: TimeLike,
    in_timezone: Union[str, pendulum.tz.Timezone, None] = None,
    to_naive: bool = False,
    as_string: Union[str, bool, None] = None,
) -> Union[Time, str]:
    """Convert a time-like value into a timezone-aware Time object or formatted string.

    Args:
        value: A time representation. Supports:
            - Time
            - pendulum.Time or pendulum.DateTime
            - datetime.time or datetime.datetime
            - strings like "14:30", "2:30 PM", "1430", "14:30:00.123", "2PM", "14h30"
            - date/time strings (e.g. "2026-01-15T23:45")
            - int (e.g. 14 → 14:00)
            - float (e.g. 14.5 → 14:30)
            - tuple like (14,), (14, 30), (14, 30, 15)

        in_timezone: Optional timezone name or object (e.g., "Europe/Berlin").
            Defaults to the local timezone. Date/time strings without an offset use this
            timezone as their wall time; strings with `Z` or an offset represent an instant
            that is converted to this timezone.

        to_naive: If True, return a timezone-naive Time object.

        as_string: If True, return time as "HH:mm:ss ZZ".
            If a format string is provided, it's passed to `pendulum.Time.format()`.

    Returns:
        Time or str: A time object or its formatted string.

    Raises:
        ValueError: If the input cannot be interpreted as a valid time.
        TypeError: If timezone is not a valid type.
    """
    # Validate and set timezone
    try:
        if in_timezone is None:
            timezone = pendulum.local_timezone()
            if isinstance(timezone, str):
                timezone = pendulum.timezone(timezone)
        elif isinstance(in_timezone, str):
            timezone = pendulum.timezone(in_timezone)
        elif isinstance(in_timezone, pendulum.tz.Timezone):
            timezone = in_timezone
        else:
            raise TypeError(f"Invalid timezone type: {type(in_timezone)}")
        if not isinstance(timezone, Timezone):
            # Should never happen
            raise TypeError(f"Invalid timezone conversion to type: {type(timezone)} ({timezone})")
    except Exception as e:
        raise ValueError(f"Invalid timezone: {in_timezone}") from e

    def finalize(t: pendulum.Time) -> Union[Time, str]:
        """Finalize the time object with timezone and formatting."""
        nonlocal timezone, in_timezone
        try:
            if to_naive:
                t = t.replace(tzinfo=None)
            # Apply timezone if not naive
            elif t.tzinfo:
                if in_timezone is not None and t.tzinfo != timezone:
                    # Convert from original timezone to selected timezone
                    # For timezone conversion, we need a reference date
                    # Use today's date as reference
                    today = cast(
                        Callable[[datetime.tzinfo | None], pendulum.DateTime], pendulum.today
                    )(t.tzinfo)
                    dt = today.at(t.hour, t.minute, t.second, t.microsecond)
                    dt = dt.in_timezone(timezone)  # Convert to target timezone
                    t = dt.time()  # Extract time component (always naive)
                    t = t.replace(tzinfo=timezone)  # Add timezone to naive time
            else:
                # Just set the timezone
                t = t.replace(tzinfo=timezone)

            if as_string:
                if isinstance(as_string, str):
                    return t.format(as_string)
                elif t.tzinfo is not None:
                    return t.format("HH:mm:ss ZZ")
                else:
                    return t.format("HH:mm:ss")

            return Time(t.hour, t.minute, t.second, t.microsecond, tzinfo=t.tzinfo)
        except Exception as e:
            raise ValueError(f"Failed to finalize time object: {t}") from e

    # Handle different input types
    try:
        if isinstance(value, Time):
            return finalize(value)

        if isinstance(value, pendulum.Time):
            return finalize(value)

        # Handle DateTime class if it exists
        if hasattr(value, "in_tz") and hasattr(value, "time"):
            return finalize(value.in_tz(timezone).time())

        if isinstance(value, datetime.time):
            base = pendulum.time(value.hour, value.minute, value.second, value.microsecond)
            return finalize(base)

        if isinstance(value, datetime.datetime):
            if value.tzinfo:
                # Convert tzinfo to a string (name or offset)
                tz_name = value.tzinfo.tzname(value)
                # Safely get Pendulum timezone
                try:
                    timezone = pendulum.timezone(cast(str, tz_name))
                except Exception:
                    # fallback to fixed offset if tz_name is something like 'UTC+02:00'
                    utc_offset = value.tzinfo.utcoffset(value)
                    if utc_offset is None:
                        utc_offset_total_seconds = 0.0
                    else:
                        utc_offset_total_seconds = utc_offset.total_seconds()
                    timezone = pendulum.FixedTimezone(int(utc_offset_total_seconds))
            pdt = pendulum.instance(value).in_tz(timezone)
            return finalize(pdt.time())

        if isinstance(value, tuple):
            if not value:
                raise ValueError("Empty tuple provided")
            # Pad tuple with zeros if needed
            padded = tuple(list(value) + [0] * (4 - len(value)))[:4]
            base = pendulum.time(*padded)
            return finalize(base)

        if isinstance(value, int):
            if value < 0 or value > 23:
                raise ValueError(f"Hour must be between 0 and 23, got {value}")
            base = pendulum.time(value, 0)
            return finalize(base)

        if isinstance(value, float):
            if value < 0 or value >= 24:
                raise ValueError(f"Hour must be between 0 and 23.999..., got {value}")
            hour = int(value)
            minutes = int((value - hour) * 60)
            seconds = int(((value - hour) * 60 - minutes) * 60)
            microseconds = int(((((value - hour) * 60 - minutes) * 60 - seconds) * 1_000_000))
            base = pendulum.time(hour, minutes, seconds, microseconds)
            return finalize(base)

        if isinstance(value, str):
            # Try our comprehensive string parser first
            try:
                parsed_time = _parse_time_string(value)
                return finalize(parsed_time)
            except ValueError as e:
                logger.trace(f"Custom parser failed for: {value} - {e}")

            # Fallback to pendulum's parser
            try:
                dt = cast(
                    pendulum.DateTime, pendulum.parse(value, tz=timezone, strict=False)
                ).in_tz(timezone)
                return finalize(dt.time())
            except Exception as e:
                logger.trace(f"Pendulum parser failed for '{value}': {e}")

            # Try parsing with ISO time prefix
            try:
                dt = cast(
                    pendulum.DateTime, pendulum.parse(f"T{value}", tz=timezone, strict=False)
                ).in_tz(timezone)
                return finalize(dt.time())
            except Exception as e:
                logger.trace(f"ISO time parser failed for 'T{value}': {e}")

            # Try parsing as part of a full datetime
            try:
                dt = cast(
                    pendulum.DateTime,
                    pendulum.parse(f"2000-01-01 {value}", tz=timezone, strict=False),
                ).in_tz(timezone)
                return finalize(dt.time())
            except Exception as e:
                logger.trace(f"Full datetime parser failed for '2000-01-01 {value}': {e}")

            # If all parsing attempts fail, raise a more specific error
            raise ValueError(f"Unable to parse time string: '{value}'")

        raise ValueError(f"Unsupported type: {type(value)}")

    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"Invalid time value: {value!r} of type: {type(value)}") from e


# ISO 8601 date-times that name one instant: an explicit "Z" or UTC offset, e.g.
# "2024-10-13T15:30:00Z", "2024-10-13T15:30:00.250+02:00", or the basic form
# "20241013T153000Z" of database timestamps. Offsets before standard time have seconds, e.g.
# "1880-01-01T00:53:28+00:53:28" in Berlin.
_ISO_INSTANT_EXTENDED = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2}(?::[0-5]\d)?)",
    re.ASCII,
)
_ISO_INSTANT_BASIC = re.compile(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z)", re.ASCII)


def _parse_iso_instant(value: str) -> Optional[pendulum.DateTime]:
    """Parse an ISO 8601 date-time with an explicit UTC designator or offset.

    These strings match none of the formats that `to_datetime` tries first (each is
    combined with a timezone name), so they used to reach `pendulum.parse` only after
    every format had failed. Parsing them directly gives the same instant at a
    fraction of the cost; this path carries most string conversions in EOS, such as
    database timestamps and API date-times.

    Args:
        value: The date-time string.

    Returns:
        The parsed date-time in the given offset, or None if `value` has another form
        or an out-of-range field, so the caller can fall back to the generic parser.
    """
    match = _ISO_INSTANT_EXTENDED.fullmatch(value) or _ISO_INSTANT_BASIC.fullmatch(value)
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(match.group(i)) for i in range(1, 7))
    fraction = match.group(7) if match.re is _ISO_INSTANT_EXTENDED else None
    offset = match.group(match.re.groups)
    tzinfo: Timezone | pendulum.FixedTimezone
    if offset == "Z":
        tzinfo = UTC
    else:
        offset_seconds = int(offset[1:3]) * 3600 + int(offset[4:6]) * 60 + int(offset[7:9] or 0)
        if offset_seconds >= 24 * 3600:
            return None
        tzinfo = pendulum.FixedTimezone((-1 if offset[0] == "-" else 1) * offset_seconds)
    try:
        # pendulum.datetime() is the factory pendulum.parse() uses, so the result also
        # keeps the fold attribute that the generic path returns.
        return pendulum.datetime(
            year,
            month,
            day,
            hour,
            minute,
            second,
            int(fraction.ljust(6, "0")) if fraction else 0,
            tz=tzinfo,
        )
    except ValueError:
        return None


@overload
def to_datetime(
    date_input: Optional[Any] = None,
    as_string: Literal[False] | None = None,
    in_timezone: Optional[Union[str, Timezone]] = None,
    to_naiv: Optional[bool] = None,
    to_maxtime: Optional[bool] = None,
) -> DateTime: ...


@overload
def to_datetime(
    date_input: Optional[Any] = None,
    as_string: str | Literal[True] = True,
    in_timezone: Optional[Union[str, Timezone]] = None,
    to_naiv: Optional[bool] = None,
    to_maxtime: Optional[bool] = None,
) -> str: ...


def to_datetime(
    date_input: Optional[Any] = None,
    as_string: Optional[Union[str, bool]] = None,
    in_timezone: Optional[Union[str, Timezone]] = None,
    to_naiv: Optional[bool] = None,
    to_maxtime: Optional[bool] = None,
) -> Union[DateTime, str]:
    """Convert a date input into a Pendulum DateTime object or a formatted string, with optional timezone handling.

    This function handles various date input formats, adjusts for timezones, and provides
    flexibility for formatting and time adjustments. Date strings without explicit timezone
    information represent wall-clock time in `in_timezone`, or in the local timezone if it is
    omitted, regardless of whether they include minutes, seconds, or fractional seconds. Pass the
    configured location's timezone as `in_timezone` to interpret its local date and time. For
    example, `2026-01-15 23:45` in `Europe/Berlin` means `2026-01-15T23:45:00+01:00`.
    Supplying this timezone during parsing preserves the local date and clock components instead
    of first assuming UTC and shifting them during conversion. Explicit offsets and Unix
    timestamps retain their instant when converted to the target timezone. Be aware that Pendulum
    DateTime objects created without a timezone default to UTC.

    Args:
        date_input (Optional[Any]): The date input to convert. Supported types include:
            - `str`: A date string in various formats (e.g., "2024-10-13", "13 Oct 2024").
            - `pendulum.DateTime`: A Pendulum DateTime object.
            - `pendulum.Date`: A Pendulum Date object, which will be converted to a datetime at the start or end of the day.
            - `datetime.datetime`: A standard Python datetime object.
            - `datetime.date`: A date object, which will be converted to a datetime at the start or end of the day.
            - `int` or `float`: A Unix timestamp, interpreted as seconds since the epoch (UTC).
            - `None`: Defaults to the current date and time, adjusted to the start or end of the day based on `to_maxtime`.

        as_string (Optional[Union[str, bool]]): Determines the output format:
            - `True`: Returns the datetime in ISO 8601 string format.
            - `"UTC"` or `"utc"`: Returns the datetime normalized to UTC as an ISO 8601 string.
            - `str`: A custom date format string for the output (e.g., "YYYY-MM-DD HH:mm:ss").
            - `False` or `None` (default): Returns a `pendulum.DateTime` object.

        in_timezone (Optional[Union[str, Timezone]]): Specifies the target timezone for the result.
            - Can be a timezone string (e.g., "UTC", "Europe/Berlin") or a `pendulum.Timezone` object.
            - Defaults to the local timezone if not provided.
            - Also defines the assumed timezone for strings without timezone information.

        to_naiv (Optional[bool]): If `True`, removes timezone information from the resulting datetime object.
            - Defaults to `False`.

        to_maxtime (Optional[bool]): Determines the time portion of the resulting datetime for date inputs:
            - `True`: Sets the time to the end of the day (23:59:59).
            - `False` or `None`: Sets the time to the start of the day (00:00:00).
            - Ignored if `date_input` includes an explicit time or if the input is a timestamp.

    Returns:
        pendulum.DateTime or str:
            - A timezone-aware Pendulum DateTime object by default.
            - A string representation if `as_string` is specified.

    Raises:
        ValueError: If `date_input` is not a valid or supported type, or if the date string cannot be parsed.

    Examples:
        >>> to_datetime("2024-10-13", as_string=True, in_timezone="UTC")
        '2024-10-13T00:00:00+00:00'

        >>> to_datetime("2024-10-13T15:30:00", in_timezone="Europe/Berlin")
        DateTime(2024, 10, 13, 15, 30, 0, tzinfo=Timezone('Europe/Berlin'))

        >>> to_datetime("2024-10-13T15:30:00Z", in_timezone="Europe/Berlin")
        DateTime(2024, 10, 13, 17, 30, 0, tzinfo=Timezone('Europe/Berlin'))

        >>> to_datetime(date(2024, 10, 13), to_maxtime=True)
        DateTime(2024, 10, 13, 23, 59, 59, tzinfo=Timezone('Local'))

        >>> to_datetime(1698784800, as_string="YYYY-MM-DD HH:mm:ss", in_timezone="UTC")
        '2024-10-31 12:00:00'
    """
    # Timezone to convert to
    timezone: Timezone | pendulum.FixedTimezone
    if in_timezone is None:
        timezone = pendulum.local_timezone()
    elif isinstance(in_timezone, Timezone):
        timezone = in_timezone
    else:
        timezone = pendulum.timezone(in_timezone)

    if isinstance(date_input, DateTime):
        dt = date_input
    elif isinstance(date_input, datetime.date) and not isinstance(date_input, datetime.datetime):
        # A calendar day, also as Date of Pendulum: the day in the target timezone.
        dt = pendulum.datetime(
            year=date_input.year, month=date_input.month, day=date_input.day, tz=timezone
        )
        if to_maxtime:
            dt = dt.end_of("day")
        else:
            dt = dt.start_of("day")
    elif (
        isinstance(date_input, str) and (iso_instant := _parse_iso_instant(date_input)) is not None
    ):
        dt = iso_instant
    elif isinstance(date_input, str):
        # Convert to timezone aware datetime
        dt = None
        formats = [
            "YYYY-MM-DD",  # Format: 2024-10-13
            "DD/MM/YY",  # Format: 13/10/24
            "DD/MM/YYYY",  # Format: 13/10/2024
            "MM-DD-YYYY",  # Format: 10-13-2024
            "D.M.YYYY",  # Format: 1.7.2024
            "YYYY.MM.DD",  # Format: 2024.10.13
            "D MMM YYYY",  # Format: 13 Oct 2024
            "D MMMM YYYY",  # Format: 13 October 2024
            "YYYY-MM-DD HH:mm:ss",  # Format: 2024-10-13 15:30:00
            "YYYY-MM-DDTHH:mm:ss",  # Format: 2024-10-13T15:30:00
        ]
        for fmt in formats:
            # DateTime input without timezone info
            try:
                fmt_tz = f"{fmt} z"
                dt_tz = f"{date_input} {timezone}"
                dt = pendulum.from_format(dt_tz, fmt_tz)
                logger.trace(
                    f"Str Fmt converted: {dt}, tz={dt.tz} from {date_input}, tz={timezone}"
                )
                break
            except ValueError as e:
                logger.trace(f"{date_input}, {fmt}, {e}")
                dt = None
        else:
            # The fallback also handles naive strings with omitted or fractional seconds.
            # Interpret their clock components directly in the resolved location/local timezone.
            # Parsing as UTC first and then converting would shift the clock and possibly the date.
            # Explicit offsets take precedence over tz in Pendulum, preserving the input instant.
            try:
                dt = cast(pendulum.DateTime, pendulum.parse(date_input, tz=timezone))
                logger.trace(
                    f"Pendulum Fmt converted: {dt}, tz={dt.tz} from {date_input}, tz={timezone}"
                )
            except pendulum.parsing.exceptions.ParserError as e:
                logger.trace(f"Date string {date_input} does not match any Pendulum formats: {e}")
                dt = None
        if dt is None:
            # Some special values
            if date_input.lower() == "infinity":
                # Subtract one year from max as max datetime will create an overflow error in certain context.
                dt = DateTime.max.subtract(years=1)
        if dt is None:
            try:
                timestamp = float(date_input)
                dt = pendulum.from_timestamp(timestamp, tz="UTC")
            except (ValueError, TypeError) as e:
                logger.trace(f"Date string {date_input} does not match timestamp format: {e}")
                dt = None
        if dt is None:
            raise ValueError(f"Date string {date_input} does not match any known formats.")
    elif date_input is None:
        dt = cast(Callable[[Timezone | pendulum.FixedTimezone], pendulum.DateTime], pendulum.now)(
            timezone
        )
    elif isinstance(date_input, datetime.datetime):
        dt = pendulum.instance(date_input)
    elif isinstance(date_input, (int, float)):
        dt = pendulum.from_timestamp(date_input, tz="UTC")
    else:
        error_msg = f"Unsupported date input type: {type(date_input)}"
        logger.error(error_msg)
        raise ValueError(error_msg)

    # Every supported input branch produces a datetime or raises above.
    if dt is None:
        raise ValueError("Datetime conversion did not produce a value")

    # Represent in target timezone
    dt_in_tz = dt.in_timezone(timezone)
    # Passed as arguments: nearly every conversion gets here, and the text is only built if the
    # level is active.
    logger.trace(
        "\nTimezone adapted to: {}\nfrom: {} tz={}\nto:   {} tz={}",
        timezone,
        dt,
        dt.timezone,
        dt_in_tz,
        dt_in_tz.tz,
    )
    dt = dt_in_tz

    # Remove timezone info if specified
    if to_naiv:
        dt = dt.naive()

    # Return as formatted string if specified
    if isinstance(as_string, str):
        if as_string.lower() == "utc":
            return dt.in_timezone("UTC").to_iso8601_string()
        else:
            return dt.format(as_string)
    if isinstance(as_string, bool) and as_string is True:
        return dt.to_iso8601_string()

    return dt


def to_wall_datetime(value: Any, in_timezone: Optional[Union[str, Timezone]] = None) -> DateTime:
    """Convert a date input whose wall-clock time without timezone applies in ``in_timezone``.

    Like `to_datetime`, but a datetime object without timezone is read as wall-clock time in
    `in_timezone` as well, like a string without timezone, and not as UTC. An explicit offset
    or timezone keeps its instant.

    Args:
        value (Any): The date input, see `to_datetime`.
        in_timezone (Optional[Union[str, Timezone]]): The timezone of an input without timezone
            and of the result. Defaults to the local timezone.

    Returns:
        DateTime: The timezone-aware moment.

    Raises:
        ValueError: If `value` is not a valid or supported date input.

    Example:
        >>> to_wall_datetime(datetime.datetime(2026, 1, 15, 7), in_timezone="Europe/Berlin")
        DateTime(2026, 1, 15, 7, 0, 0, tzinfo=Timezone('Europe/Berlin'))
    """
    if isinstance(value, datetime.datetime) and value.tzinfo is None:
        value = value.isoformat()
    return to_datetime(value, in_timezone=in_timezone)


def to_iso_date(value: datetime.date | str) -> Date:
    """Return a written ISO calendar date without interpreting it as an instant."""
    if isinstance(value, datetime.datetime):
        raise ValueError("An ISO calendar date must not include a time")
    parsed = value if isinstance(value, datetime.date) else datetime.date.fromisoformat(value)
    return pendulum.date(parsed.year, parsed.month, parsed.day)


def to_aware_iso_datetime(value: datetime.datetime | str, *, in_timezone: str) -> DateTime:
    """Parse an ISO instant with an explicit timezone and convert it to the requested zone."""
    parsed = (
        value
        if isinstance(value, datetime.datetime)
        else datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    )
    if parsed.tzinfo is None:
        raise ValueError("An ISO date-time requires a timezone")
    return to_datetime(parsed.astimezone(datetime.timezone.utc), in_timezone=in_timezone)


# to duration helper
def duration_to_iso8601(duration: pendulum.Duration) -> str:
    """Convert pendulum.Duration to ISO-8601 duration string."""
    total_seconds = int(duration.total_seconds())

    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)

    parts = ["P"]
    if days:
        parts.append(f"{days}D")

    time_parts = []
    if hours:
        time_parts.append(f"{hours}H")
    if minutes:
        time_parts.append(f"{minutes}M")
    if seconds:
        time_parts.append(f"{seconds}S")

    if time_parts:
        parts.append("T")
        parts.extend(time_parts)
    elif len(parts) == 1:  # zero duration
        parts.append("T0S")

    return "".join(parts)


# Units of the duration strings EOS understands, in seconds.
_DURATION_UNITS: dict[str, float] = {
    **dict.fromkeys(("week", "weeks"), 604800),
    **dict.fromkeys(("day", "days"), 86400),
    **dict.fromkeys(("hour", "hours", "hr", "hrs", "h"), 3600),
    **dict.fromkeys(("minute", "minutes", "min", "mins", "m"), 60),
    **dict.fromkeys(("second", "seconds", "sec", "secs", "s"), 1),
}


def _parse_duration(text: str) -> Duration:
    """Parse a duration string, see `to_duration`.

    Only forms that name a duration are accepted. A date or a part that is not understood is an
    error: guessing would silently change the duration.

    Args:
        text: The duration string without surrounding white space.

    Returns:
        The duration.

    Raises:
        ValueError: If the string is no duration.
    """
    try:
        if text.startswith("P"):
            parsed = pendulum.parse(text)
            if not isinstance(parsed, pendulum.Duration):
                raise ValueError("No duration")
            return parsed
        if re.fullmatch(r"[+-]?\d+(\.\d+)?", text):
            return pendulum.duration(seconds=float(text))
        if clock := re.fullmatch(r"T?(\d{1,2}):([0-5]\d)(?::([0-5]\d(?:[.,]\d+)?))?", text):
            hours, minutes, seconds = clock.groups(default="0")
            return pendulum.duration(
                hours=int(hours), minutes=int(minutes), seconds=float(seconds.replace(",", "."))
            )

        # Handle strings like "2 days 5 hours 30 minutes" or "900.0 seconds", and the ones
        # Pendulum writes (`in_words()`), e.g. "1 week 1 day".
        # Every part must be understood: one that is left out would change the duration.
        # The words can not overlap, so the time to find them only grows with the length.
        words = [
            word for word in re.findall(r"[\d.]+|[^\W\d]+|[^\s,]", text.lower()) if word != "and"
        ]
        # A dot at the edge of a number is a separator that is not understood.
        if not words or any(word[0] == "." or word[-1] == "." for word in words):
            raise ValueError("No duration")
        return pendulum.duration(
            seconds=sum(
                float(value) * _DURATION_UNITS[unit]
                for value, unit in zip(words[::2], words[1::2], strict=True)
            )
        )
    except (KeyError, OverflowError, ValueError) as ex:  # Overflow: "inf hours"
        error_msg = f"Invalid time string format '{text}'"
        logger.error(error_msg)
        raise ValueError(error_msg) from ex


@overload
def to_duration(
    input_value: Union[
        Duration, datetime.timedelta, str, int, float, Tuple[int, int, int, int], List[int]
    ],
    as_string: Literal[False] | None = None,
) -> Duration: ...


@overload
def to_duration(
    input_value: Union[
        Duration, datetime.timedelta, str, int, float, Tuple[int, int, int, int], List[int]
    ],
    as_string: str | Literal[True] = True,
) -> str: ...


def to_duration(
    input_value: Union[
        Duration, datetime.timedelta, str, int, float, Tuple[int, int, int, int], List[int]
    ],
    as_string: Optional[Union[str, bool]] = None,
) -> Union[Duration, str]:
    """Converts various input types into a `pendulum.Duration` or a formatted duration string.

    Args:
        input_value (Union[Duration, timedelta, str, int, float, tuple, list]):
            The input value to convert into a duration.
            Supported types include:

            - `pendulum.Duration`: Returned unchanged unless formatting is requested.
            - `datetime.timedelta`: Converted based on total seconds.
            - `str`: A duration expression (e.g., `"15 minutes"`, `"2 hours"`), an ISO-8601
              duration (`"PT15M"`), a clock time (`"HH:MM"`, `"HH:MM:SS"` or `"HH:MM:SS.f"`), or a
              number of seconds (`"900"`).
            - `int` or `float`: Interpreted as a number of seconds.
            - `tuple` or `list`: Must be `(days, hours, minutes, seconds)`.

        as_string (Optional[Union[str, bool]]):
            Controls the output format of the returned duration:

            - `None` or `False` (default):
                Returns a `pendulum.Duration` object.
            - `True`:
                Returns an ISO-8601 duration string (e.g., `"PT15M"`).
            - `"human"`:
                Returns a human-readable form (e.g., `"15 minutes"`).
            - `"pandas"`:
                Returns a Pandas frequency string such as:
                - `"1h"` for 1 hour
                - `"15min"` for 15 minutes
                - `"900s"` for 900 seconds
            - `str`:
                A custom format pattern. The following format tokens are supported:
                - `{S}` → total seconds
                - `{M}` → total minutes (integer)
                - `{H}` → total hours (integer)
                - `{f}` → human-friendly representation (Pendulum `in_words()`)

    Example:
                    `"Duration: {M} minutes"` → `"Duration: 15 minutes"`

    Returns:
        Union[Duration, str]:
            - A `pendulum.Duration` if no formatting is requested.
            - A formatted string depending on the `as_string` option.

    Raises:
        ValueError:
            - If the input type is unsupported.
            - If a duration string cannot be parsed.
            - If `as_string` contains an unsupported format option.

    Examples:
        >>> to_duration("15 minutes")
        <Duration [900 seconds]>

        >>> to_duration("15 minutes", as_string=True)
        'PT15M'

        >>> to_duration("15 minutes", as_string="human")
        '15 minutes'

        >>> to_duration("90 seconds", as_string="pandas")
        '90s'

        >>> to_duration("15 minutes", as_string="{M}m")
        '15m'
    """
    # ---- normalize to pendulum.Duration ----
    duration = None

    if isinstance(input_value, Duration):
        duration = input_value

    elif isinstance(input_value, datetime.timedelta):
        duration = pendulum.duration(seconds=input_value.total_seconds())

    elif isinstance(input_value, (int, float)):
        duration = pendulum.duration(seconds=input_value)

    elif isinstance(input_value, (tuple, list)):
        if len(input_value) != 4:
            error_msg = f"Expected tuple/list length 4, got {len(input_value)}"
            logger.error(error_msg)
            raise ValueError(error_msg)
        days, hours, minutes, seconds = input_value
        duration = pendulum.duration(days=days, hours=hours, minutes=minutes, seconds=seconds)

    elif isinstance(input_value, str):
        # Mitigate ReDoS vulnerability (#494) by checking input string length.
        if len(input_value) > MAX_DURATION_STRING_LENGTH:
            error_msg = (
                f"Input string exceeds maximum allowed length ({MAX_DURATION_STRING_LENGTH})."
            )
            logger.error(error_msg)
            raise ValueError(error_msg)
        duration = _parse_duration(input_value.strip())

    else:
        error_msg = f"Unsupported input type: {type(input_value)}"
        logger.error(error_msg)
        raise ValueError(error_msg)

    # ---- now apply as_string rules ----
    if not as_string:
        return duration

    total_seconds = int(duration.total_seconds())

    # Boolean True → ISO-8601
    if as_string is True:
        return duration_to_iso8601(duration)

    # Human-readable
    if as_string == "human":
        return duration.in_words()

    # Pandas frequency
    if as_string == "pandas":
        if total_seconds <= 0:
            error_msg = (
                f"Cannot express a non-positive duration ({total_seconds} seconds) "
                "as a pandas frequency string."
            )
            logger.error(error_msg)
            raise ValueError(error_msg)
        # hours?
        if total_seconds % 3600 == 0:
            return f"{total_seconds // 3600}h"
        # minutes?
        if total_seconds % 60 == 0:
            return f"{total_seconds // 60}min"
        # else seconds (fallback)
        return f"{total_seconds}s"

    # Custom format string
    if isinstance(as_string, str):
        return as_string.format(
            S=total_seconds,
            M=total_seconds // 60,
            H=total_seconds // 3600,
            f=duration.in_words(),
        )

    error_msg = f"Unsupported as_string value: {as_string}"
    logger.error(error_msg)
    raise ValueError(error_msg)


# Timezone names that are semantically identical to UTC and should be
# canonicalized.  Keys are lower-cased for case-insensitive matching.
_UTC_ALIASES: dict[str, str] = {
    "utc": "UTC",
    "gmt": "UTC",
    "z": "UTC",
    "etc/utc": "UTC",
    "etc/gmt": "UTC",
    "etc/gmt+0": "UTC",
    "etc/gmt-0": "UTC",
    "etc/gmt0": "UTC",
    "etc/greenwich": "UTC",
    "etc/universal": "UTC",
    "etc/zulu": "UTC",
}


def _canonicalize_tz_name(name: str) -> str:
    """Return 'UTC' when *name* is a known UTC alias, otherwise return unchanged."""
    return _UTC_ALIASES.get(name.lower(), name)


def _is_timezone_name(name: Optional[str]) -> bool:
    """Return whether *name* names a timezone Pendulum (and the IANA database) knows."""
    if not isinstance(name, str) or not name:
        return False
    try:
        pendulum.timezone(name)
    except (ValueError, KeyError):
        return False
    return True


@overload
def to_timezone(
    utc_offset: Optional[float] = None,
    location: Optional[Tuple[float, float]] = None,
    as_string: Literal[True] = True,
    date_time: Optional[datetime.datetime] = None,
) -> str: ...


@overload
def to_timezone(
    utc_offset: Optional[float] = None,
    location: Optional[Tuple[float, float]] = None,
    as_string: Literal[False] | None = None,
    date_time: Optional[datetime.datetime] = None,
) -> Timezone: ...


def to_timezone(
    utc_offset: Optional[float] = None,
    location: Optional[Tuple[float, float]] = None,
    as_string: Optional[bool] = False,
    date_time: Optional[datetime.datetime] = None,
) -> Union[Timezone, str]:
    """Determines the timezone by UTC offset, geographic location, a date-time, or the local system.

    Timezone names that are semantically equivalent to UTC (e.g. ``GMT``, ``Z``,
    ``Etc/GMT``) are canonicalized to ``"UTC"`` before returning.

    By default, it returns a `Timezone` object representing the timezone.
    If `as_string` is set to `True`, the function returns the timezone name as a string instead.

    Args:
        utc_offset (Optional[float]): UTC offset in hours. Positive for UTC+, negative for UTC-.
            Gives the ``Etc/GMT`` zone of the offset; these exist for whole hours from -12 to +14.
        location (Optional[Tuple[float,float]]): A tuple containing latitude and longitude as floats.
        as_string (Optional[bool]):
            - If `True`, returns the timezone as a string (e.g., "America/New_York").
            - If `False` or not provided, returns a `Timezone` object for the timezone.
        date_time (Optional[datetime.datetime]): A timezone-aware date-time (also a pandas
            ``Timestamp`` or a Pendulum ``DateTime``). Gives the named timezone of its ``tzinfo``
            (zoneinfo, pytz, Pendulum, ``datetime.timezone.utc``), else the ``Etc/GMT`` zone of
            its UTC offset (e.g. for ``UTC+02:00`` fixed offsets or dateutil timezones).

    Returns:
        Union[Timezone, str]:
            - A timezone name as a string (e.g., "America/New_York") if `as_string` is `True`.
            - A `Timezone` object if `as_string` is `False` or not provided.

    Raises:
        ValueError: If invalid inputs are provided, e.g. a UTC offset without an ``Etc/GMT``
            zone (not a whole hour, or outside -12 to +14) or a naive ``date_time``.

    Example:
        >>> to_timezone(utc_offset=5, as_string=True)
        'Etc/GMT-5'

        >>> to_timezone(date_time=to_datetime("2024-10-13T15:30:00", in_timezone="Europe/Berlin"), as_string=True)
        'Europe/Berlin'

        >>> to_timezone(location=(40.7128, -74.0060))
        <Timezone [America/New_York]>

        >>> to_timezone()
        <Timezone [America/New_York]>  # Returns local timezone
    """
    if utc_offset is not None:
        if not isinstance(utc_offset, (int, float)):
            raise ValueError("UTC offset must be an integer or float representing hours.")
        if not -24 <= utc_offset <= 24:
            raise ValueError("UTC offset must be within the range -24 to +24 hours.")

        # Offset of exactly 0 is plain UTC – no need for Etc/GMT+0 etc.
        if utc_offset == 0:
            if as_string:
                return "UTC"
            return pendulum.timezone("UTC")

        # Convert UTC offset to an Etc/GMT-compatible format.
        # NOTE: Etc/GMT sign convention is *inverted* relative to the common
        # expectation: Etc/GMT+5 means UTC-5.  We therefore flip the sign.
        hours = int(utc_offset)
        sign = "-" if utc_offset >= 0 else "+"
        offset_str = f"Etc/GMT{sign}{abs(hours)}"
        if hours != utc_offset or not _is_timezone_name(offset_str):
            raise ValueError(
                f"No timezone for UTC offset {utc_offset} hours: Etc/GMT zones exist for whole "
                "hours from -12 to +14 only."
            )

        if as_string:
            return offset_str
        return pendulum.timezone(offset_str)

    # Handle location-based lookup
    if location is not None:
        try:
            lat, lon = location
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError(f"Invalid latitude/longitude: {lat}, {lon}")
            # tzfpy loads its timezone polygons (~25 MB) on first use; import it
            # only when a location lookup is actually needed.
            from tzfpy import get_tz

            tz_name = get_tz(lon, lat)
            if not tz_name:
                raise ValueError(
                    f"No timezone found for coordinates: latitude {lat}, longitude {lon}"
                )
        except Exception as e:
            raise ValueError(f"Error determining timezone for location {location}: {e}") from e

        tz_name = _canonicalize_tz_name(tz_name)

        if as_string:
            return tz_name
        return pendulum.timezone(tz_name)

    # Handle the timezone of a date-time
    if date_time is not None:
        tzinfo = getattr(date_time, "tzinfo", None)
        if tzinfo is None:
            raise ValueError(f"Date-time without timezone: {date_time}")
        # zoneinfo names its zone `key`, pytz `zone`, Pendulum `name`; str() covers the rest.
        for candidate in (
            getattr(tzinfo, "key", None),
            getattr(tzinfo, "zone", None),
            getattr(tzinfo, "name", None),
            str(tzinfo),
        ):
            if _is_timezone_name(candidate):
                zone_name = _canonicalize_tz_name(cast(str, candidate))
                if as_string:
                    return zone_name
                return pendulum.timezone(zone_name)
        offset = date_time.utcoffset()
        offset_hours = offset.total_seconds() / 3600 if offset is not None else 0.0
        if as_string:
            return to_timezone(utc_offset=offset_hours, as_string=True)
        return to_timezone(utc_offset=offset_hours)

    # Fallback to local timezone
    local_tz = pendulum.local_timezone()
    if isinstance(local_tz, str):
        local_tz = pendulum.timezone(_canonicalize_tz_name(local_tz))
    else:
        local_tz = pendulum.timezone(_canonicalize_tz_name(local_tz.name))
    if as_string:
        return local_tz.name
    return local_tz


def hours_in_day(dt: Optional[DateTime] = None) -> int:
    """Returns the number of hours in the given date's day, considering DST transitions.

    Args:
        dt (Optional[pendulum.DateTime]): The date to check (no time component).

    Returns:
        int: The number of hours in the day (23, 24, or 25).
    """
    if dt is None:
        dt = to_datetime()

    # Start and end of the day in the local timezone
    start_of_day = pendulum.datetime(dt.year, dt.month, dt.day, 0, 0, 0, tz=dt.timezone)
    end_of_day = start_of_day.add(days=1)

    # Calculate the difference in hours between the two
    duration = end_of_day - start_of_day
    return int(duration.total_hours())


class DatetimesComparisonResult:
    """Encapsulates the result of comparing two Pendulum DateTime objects.

    Attributes:
        equal (bool): Indicates whether the two datetimes are exactly equal
            (including timezone and DST state).
        same_instant (bool): Indicates whether the two datetimes represent the same
            point in time, regardless of their timezones.
        time_diff (float): The time difference between the two datetimes in seconds.
        timezone_diff (bool): Indicates whether the timezones of the two datetimes are different.
        dst_diff (bool): Indicates whether the two datetimes differ in their DST states.
        approximately_equal (bool): Indicates whether the time difference between the
            two datetimes is within the specified tolerance.
        ge (bool): True if `dt1` is greater than or equal to `dt2`.
        gt (bool): True if `dt1` is strictly greater than `dt2`.
        le (bool): True if `dt1` is less than or equal to `dt2`.
        lt (bool): True if `dt1` is strictly less than `dt2`.
    """

    def __init__(
        self,
        equal: bool,
        same_instant: bool,
        time_diff: float,
        timezone_diff: bool,
        dst_diff: bool,
        approximately_equal: bool,
    ):
        self.equal = equal
        self.same_instant = same_instant
        self.time_diff = time_diff
        self.timezone_diff = timezone_diff
        self.dst_diff = dst_diff
        self.approximately_equal = approximately_equal

    @property
    def ge(self) -> bool:
        """Greater than or equal: True if `dt1` >= `dt2`."""
        return self.equal or self.time_diff >= 0

    @property
    def gt(self) -> bool:
        """Strictly greater than: True if `dt1` > `dt2`."""
        return not self.equal and self.time_diff > 0

    @property
    def le(self) -> bool:
        """Less than or equal: True if `dt1` <= `dt2`."""
        return self.equal or self.time_diff <= 0

    @property
    def lt(self) -> bool:
        """Strictly less than: True if `dt1` < `dt2`."""
        return not self.equal and self.time_diff < 0

    def __repr__(self) -> str:
        return (
            f"ComparisonResult(equal={self.equal}, "
            f"same_instant={self.same_instant}, "
            f"time_diff={self.time_diff}, "
            f"timezone_diff={self.timezone_diff}, "
            f"dst_diff={self.dst_diff}, "
            f"approximately_equal={self.approximately_equal}, "
            f"ge={self.ge}, gt={self.gt}, le={self.le}, lt={self.lt})"
        )


def start_of_day(moment: DateTime) -> DateTime:
    """Return the first moment of the local calendar day, also if midnight is skipped or repeated.

    ``DateTime.start_of("day")`` can return 23:00 of the day before if the clock skips midnight,
    as in America/Santiago, and the second midnight if there are two. Otherwise both are the same.

    Args:
        moment: Any moment of the day, in the time zone of the day.

    Returns:
        The first moment with the same local date.
    """
    first = moment.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    if first.date() == moment.date():
        return first
    return moment.replace(hour=0, minute=0, second=0, microsecond=0, fold=1)


def compare_datetimes(
    dt1: DateTime,
    dt2: DateTime,
    tolerance: Optional[Union[int, pendulum.Duration]] = None,
) -> DatetimesComparisonResult:
    """Compares two Pendulum DateTime objects with precision, including DST and timezones.

    This function evaluates various aspects of the relationship between two datetime objects:
    - Exact equality, including timezone and DST state.
    - Whether they represent the same instant in time (ignoring timezones).
    - The absolute time difference in seconds.
    - Differences in timezone and DST state.
    - Approximate equality based on a specified tolerance.
    - Greater or lesser comparisons.

    Args:
        dt1 (pendulum.DateTime): The first datetime object to compare.
        dt2 (pendulum.DateTime): The second datetime object to compare.
        tolerance (Optional[Union[int, pendulum.Duration]]): An optional tolerance for comparison.
            - If an integer is provided, it is interpreted as seconds.
            - If a `pendulum.Duration` is provided, its total seconds are used.
            - If not provided, no tolerance is applied.

    Returns:
        DatetimesComparisonResult: An object containing the results of the comparison, including:
            - `equal`: Whether the datetimes are exactly equal.
            - `same_instant`: Whether the datetimes represent the same instant.
            - `time_diff`: The time difference in seconds.
            - `timezone_diff`: Whether the timezones differ.
            - `dst_diff`: Whether the DST states differ.
            - `approximately_equal`: Whether the time difference is within the tolerance.
            - `ge`, `gt`, `le`, `lt`: Relational comparisons between the two datetimes.

    Examples:
        Compare two datetimes exactly:
        >>> dt1 = pendulum.datetime(2023, 7, 1, 12, tz='Europe/Berlin')
        >>> dt2 = pendulum.datetime(2023, 7, 1, 12, tz='UTC')
        >>> compare_datetimes(dt1, dt2)
        DatetimesComparisonResult(equal=False, same_instant=True, time_diff=7200, timezone_diff=True, dst_diff=False, approximately_equal=False, ge=False, gt=False, le=True, lt=True)

        Compare with a tolerance:
        >>> compare_datetimes(dt1, dt2, tolerance=7200)
        DatetimesComparisonResult(equal=False, same_instant=True, time_diff=7200, timezone_diff=True, dst_diff=False, approximately_equal=True, ge=False, gt=False, le=True, lt=True)
    """
    # Normalize tolerance to seconds
    tolerance_seconds: float
    if tolerance is None:
        tolerance_seconds = 0
    elif isinstance(tolerance, pendulum.Duration):
        tolerance_seconds = tolerance.total_seconds()
    else:
        tolerance_seconds = int(tolerance)

    # Strict equality check (includes timezone and DST)
    is_equal = dt1.in_tz("UTC") == dt2.in_tz("UTC")

    # Instant comparison (point in time, might be in different timezones)
    is_same_instant = dt1.int_timestamp == dt2.int_timestamp

    # Time difference calculation. Throws exception if diverging timezone awareness.
    time_diff = dt1.int_timestamp - dt2.int_timestamp

    # Timezone comparison
    timezone_diff = dt1.timezone_name != dt2.timezone_name

    # DST state comparison
    dst_diff = dt1.is_dst() != dt2.is_dst()

    # Tolerance-based approximate equality
    is_approximately_equal = abs(time_diff) <= tolerance_seconds

    return DatetimesComparisonResult(
        equal=is_equal,
        same_instant=is_same_instant,
        time_diff=time_diff,
        timezone_diff=timezone_diff,
        dst_diff=dst_diff,
        approximately_equal=is_approximately_equal,
    )
