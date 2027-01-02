"""Quarter-hour values, load steps and tap changes of the measured grid connections.

The raw readings stay in the measurements of EOS. Going through months of them takes long, so
this archive keeps what the evaluation needs. It is one file, can be rebuilt from the
measurements as far as they are still stored, and is only replaced as a whole. The irradiance and
older values can not be read again. So a known value is only replaced by another one, never by a
missing one.
"""

import io
import json
import struct
import threading
import zipfile
import zlib
from pathlib import Path
from typing import Any, Optional

import numpy as np
from loguru import logger

from akkudoktoreos.utils.datetimeutil import to_datetime

VERSION = 1
# An interrupted write can still run when the next one starts.
_WRITING = threading.Lock()
# What a damaged or foreign file raises on reading.
READ_ERRORS = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    EOFError,
    NotImplementedError,
    RuntimeError,
    struct.error,
    zlib.error,
    zipfile.BadZipFile,
)
QUARTER_S = 900
TRANSFORMER = "transformer"


def voltage_column(connection: str) -> str:
    """Return the name of the column with the voltage of a connection."""
    return f"voltage/{connection}"


def power_column(connection: str) -> str:
    """Return the name of the column with the own power of a connection."""
    return f"power/{connection}"


def slow_column(name: str) -> str:
    """Return the column that is 1 where the readings of a connection are too seldom for steps."""
    return f"slow/{name}"


def searched_column(connection: str) -> str:
    """Return the name of the column that marks where tap changes of a connection were searched."""
    return f"searched/{connection}"


def kept_path(path: Path, reason: str) -> Path:
    """Return the name under which an archive file is kept that is not used any more."""
    time = to_datetime(as_string="YYYYMMDDTHHmmss", in_timezone="UTC")
    return path.with_name(f"{path.name}.{reason}-{time}")


class GridLoadArchive:
    """Values per quarter hour, one row each, and events per connection.

    Attributes:
        signature: What the values were made from. Another signature makes them worthless.
        done_until: Number of the first quarter hour since the epoch that is not evaluated yet.
        quarter: Number of the quarter hour since the epoch of each row, ascending.
        columns: Values per row by name: ``sun`` [kW/m2], voltages [V], powers [W].
        events: Per name an array with one row per event, its time in seconds first.
    """

    def __init__(self, signature: str = "") -> None:
        """Start an empty archive."""
        self.signature = signature
        self.done_until: Optional[int] = None
        self.quarter: np.ndarray = np.zeros(0, dtype=np.int64)
        self.columns: dict[str, np.ndarray] = {}
        self.events: dict[str, np.ndarray] = {}

    def column(self, name: str) -> np.ndarray:
        """Return a column; NaN in all rows if there is none."""
        values = self.columns.get(name)
        return np.full(len(self.quarter), np.nan) if values is None else values

    def add(
        self,
        first: int,
        values: dict[str, np.ndarray],
        events: dict[str, np.ndarray],
        read_until: Optional[int] = None,
    ) -> None:
        """Add the quarter hours from ``first`` on and replace those already there.

        A missing value does not replace a known one. The events of a connection are replaced in
        the quarter hours in which it has a voltage (load steps) or was searched (tap changes).

        Args:
            first: Number of the first quarter hour.
            values: Columns of equal length.
            events: Events in the time of these quarter hours.
            read_until: Number of the quarter hour after the last reading. Readings that are too
                seldom give no value, but they are evaluated.
        """
        count = len(next(iter(values.values())))
        added = np.arange(first, first + count, dtype=np.int64)
        keep = (self.quarter < first) | (self.quarter >= first + count)
        measured = np.zeros(count, dtype=bool)
        merged_values = {}
        for name in {*self.columns, *values}:
            known = np.full(count, np.nan)
            known[self.quarter[~keep] - first] = self.column(name)[~keep]
            new = values.get(name)
            if new is not None:
                known = np.where(np.isfinite(new), new, known)
                if name != "sun":
                    measured |= np.isfinite(new)
            merged_values[name] = known
        self._add_events(first, values, events)
        quarter = np.concatenate([self.quarter[keep], added])
        order = np.argsort(quarter)
        self.columns = {
            name: np.concatenate([self.column(name)[keep], new])[order]
            for name, new in merged_values.items()
        }
        self.quarter = quarter[order]
        ends = [first + int(np.flatnonzero(measured)[-1]) + 1] if measured.any() else []
        if read_until is not None and read_until > first:
            ends.append(min(read_until, first + count))
        if ends:
            self.done_until = max(self.done_until or 0, *ends)

    def _add_events(
        self, first: int, values: dict[str, np.ndarray], events: dict[str, np.ndarray]
    ) -> None:
        """Replace the events of the quarter hours that were evaluated."""
        for name, new in events.items():
            old = self.events.get(name)
            if old is not None:
                kind, _, connection = name.partition("/")
                column = searched_column if kind == "taps" else voltage_column
                evaluated = np.isfinite(values.get(column(connection), np.zeros(0)))
                quarters = np.concatenate(
                    [first + np.flatnonzero(evaluated), (new[:, 0] // QUARTER_S).astype(np.int64)]
                )
                stays = ~np.isin((old[:, 0] // QUARTER_S).astype(np.int64), quarters)
                new = np.concatenate([old[stays], new])
            self.events[name] = new[np.argsort(new[:, 0], kind="stable")]

    def end(self) -> Optional[int]:
        """Return the number of the quarter hour after the last measured value, None without one."""
        known = np.zeros(len(self.quarter), dtype=bool)
        for name, values in self.columns.items():
            if name != "sun":
                known |= np.isfinite(values)
        return int(self.quarter[known][-1]) + 1 if known.any() else None

    def keep_newest(self, count: int) -> None:
        """Remove the oldest values and events if there are more quarter hours than ``count``.

        The number counts and not the age: a clock that is far ahead for a moment deletes nothing.
        """
        if len(self.quarter) <= count:
            return
        self.columns = {name: values[-count:] for name, values in self.columns.items()}
        self.quarter = self.quarter[-count:]
        start_s = float(self.quarter[0]) * QUARTER_S
        self.events = {name: rows[rows[:, 0] >= start_s] for name, rows in self.events.items()}

    def drop_from(self, quarter: int) -> None:
        """Forget all values and events from a quarter hour on, after a clock that was ahead.

        The irradiance stays, the right values replace it in time.
        """
        if self.done_until is not None:
            self.done_until = min(self.done_until, quarter)
        end = self.end()
        if end is None or end <= quarter:
            return
        for name, values in self.columns.items():
            if name != "sun":
                values[self.quarter >= quarter] = np.nan
        self.events = {
            name: rows[rows[:, 0] < quarter * QUARTER_S] for name, rows in self.events.items()
        }
        end = self.end()
        if end is None or self.done_until is None:
            self.done_until = None
        else:
            self.done_until = min(self.done_until, end)

    def restart(
        self, signature: str, connections: set[str], transformer: bool, *, place: bool = True
    ) -> None:
        """Let all stored measurements be evaluated again.

        Values of the same source stay until the new evaluation replaces them: EOS may keep the
        readings for a shorter time than the archive.

        Args:
            signature: What the new values are made from.
            connections: Names of the connections whose source is the same.
            transformer: Whether the source of the transformer load is the same.
            place: Whether the location is the same. With another one the load steps were
                searched in the wrong hours, so they do not stay.
        """

        def same(name: str) -> bool:
            if name == TRANSFORMER:
                return transformer
            kind, _, connection = name.partition("/")
            if kind == "searched" and not place:
                return False
            return name == "sun" or connection in connections

        self.signature = signature
        self.columns = {name: values for name, values in self.columns.items() if same(name)}
        self.events = {name: rows for name, rows in self.events.items() if place and same(name)}
        self.done_until = None

    def save(self, path: Path) -> None:
        """Write the archive; the previous file stays until the new one is complete.

        Raises:
            OSError: If the file can not be written.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = {"version": VERSION, "signature": self.signature, "done_until": self.done_until}
        arrays: dict[str, Any] = {
            "meta": np.array(json.dumps(meta)),
            "quarter": self.quarter,
            **{f"column/{name}": values for name, values in self.columns.items()},
            **{f"event/{name}": rows for name, rows in self.events.items()},
        }
        temporary = path.with_suffix(".tmp")
        with _WRITING:
            with temporary.open("wb") as file:
                np.savez_compressed(file, **arrays)
            temporary.replace(path)

    @classmethod
    def load(cls, path: Path) -> "GridLoadArchive":
        """Read an archive; an empty one if there is none or the file is damaged.

        A damaged file is kept under another name.

        Raises:
            OSError: If the file is there and can not be read now.
        """
        archive = cls()
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            return archive
        try:
            with np.load(io.BytesIO(content), allow_pickle=False) as stored:
                meta = json.loads(str(stored["meta"]))
                if meta["version"] != VERSION:
                    raise ValueError(f"it has the version {meta['version']}")
                quarter = stored["quarter"]
                columns = {n[7:]: stored[n] for n in stored.files if n.startswith("column/")}
                events = {n[6:]: stored[n] for n in stored.files if n.startswith("event/")}
                signature, done_until = str(meta["signature"]), meta["done_until"]
                if any(len(values) != len(quarter) for values in columns.values()):
                    raise ValueError("the columns differ in length")
                if done_until is not None and not isinstance(done_until, int):
                    raise ValueError("the end of the evaluation is no number")
        except READ_ERRORS as error:
            invalid = kept_path(path, "invalid")
            logger.warning(
                "The archive of the grid load index is damaged and is built again, the old file "
                "is kept as {}: {}",
                invalid,
                error,
            )
            path.replace(invalid)
            return archive
        archive.signature, archive.done_until = signature, done_until
        archive.quarter, archive.columns, archive.events = quarter, columns, events
        return archive
