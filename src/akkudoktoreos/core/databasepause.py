"""Pause of all database writes while the files of the database are copied for a backup.

A backup copies the files one part after the other. A write during the copy would leave old and new
parts side by side, and the database in the backup would be damaged.
"""

import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

from loguru import logger

# Writes start again after this time, also if nobody reports the end of the backup.
MAX_PAUSE_SECONDS = 3600
# A write that already runs when the pause starts gets this time to finish.
DRAIN_SECONDS = 30


class DatabasePausedError(RuntimeError):
    """The database refuses a write because a backup copies its files."""


class DatabaseWritePause:
    """Counts running writes and refuses new ones during a pause.

    Writes run in worker threads of several event loops, so this uses a lock for threads.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Start without a pause."""
        self._clock = clock
        self._condition = threading.Condition()
        self._writers = 0
        self._until: Optional[float] = None

    def begin(self) -> None:
        """Refuse new writes. Does not wait, so a later `resume` always ends this pause."""
        with self._condition:
            self._until = self._clock() + MAX_PAUSE_SECONDS

    def wait_for_writes(self) -> None:
        """Wait for the writes that ran when the pause began.

        Raises:
            TimeoutError: If they do not end in time, or the pause ended meanwhile. Writes are
                allowed again then.
        """
        with self._condition:
            if not self._condition.wait_for(lambda: self._writers == 0, DRAIN_SECONDS):
                self._until = None
                raise TimeoutError(
                    f"The running database writes did not end within {DRAIN_SECONDS} s"
                )
            if not self._is_active():
                raise TimeoutError("The pause ended before the running database writes did")
        logger.info("Database writes paused for a backup")

    def resume(self) -> bool:
        """Allow writes again.

        Returns:
            True if a pause ended, False if there was none.
        """
        with self._condition:
            active = self._is_active()
            self._until = None
        if active:
            logger.info("Database writes resumed")
        return active

    @property
    def active(self) -> bool:
        """Return whether writes are refused."""
        with self._condition:
            return self._is_active()

    def _is_active(self) -> bool:
        if self._until is not None and self._clock() >= self._until:
            self._until = None
            logger.warning(
                f"No end of the backup reported after {MAX_PAUSE_SECONDS // 60} minutes: EOS writes "
                "to the database again. The database in a backup that still runs can be damaged."
            )
        return self._until is not None

    @contextmanager
    def writing(self) -> Iterator[None]:
        """Run one write; a pause waits until it ends.

        Raises:
            DatabasePausedError: If writes are paused.
        """
        with self._condition:
            if self._is_active():
                raise DatabasePausedError("Database writes are paused for a backup")
            self._writers += 1
        try:
            yield
        finally:
            with self._condition:
                self._writers -= 1
                self._condition.notify_all()
