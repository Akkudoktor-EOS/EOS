"""Compilation switch for the numeric device and kernel functions.

``njit`` compiles a function with numba (nopython mode, cached on disk). With the
environment variable ``NUMBA_DISABLE_JIT=1`` numba leaves the functions as plain
Python, so everything also runs (slowly) without a compiler, e.g. for debugging.

The cached code of a function also holds the functions and constants it uses from other
files, but numba only checks the source file of the function itself. After a change of
another file it would go on with the old code. ``_Sources`` therefore ties the cache to all
EOS sources and to the versions of Python, numba and numpy.

The cache only saves compile time. numba picks its folder when the function is defined and
raises if there is none or if it cannot write there later. The EOS server imports its
modules as root and then switches to another user, so every plan failed. Here the folder is
picked on the first compilation, and a cache problem is only logged. The sources are read
on import: if they change before the first compilation, e.g. by an update under a running
server, the compiled code is the old one or a mix, and it is not cached.
"""

import contextlib
import hashlib
import os
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar, cast

import numba
import numpy as np
from loguru import logger
from numba.core.caching import (
    CompileResultCacheImpl,
    FunctionCache,
    InTreeCacheLocator,
    NullCache,
    UserProvidedCacheLocator,
    UserWideCacheLocator,
)

F = TypeVar("F", bound=Callable[..., Any])

# Folder set by ``set_cache_folder``.
_cache_folder: Optional[Path] = None

# Whether a cache problem was logged as a warning. Further ones are debug messages.
_warned = False


def set_cache_folder(folder: Optional[Path]) -> None:
    """Set the folder for the compiled functions.

    Applies to functions that are compiled for the first time afterwards. The environment
    variable ``NUMBA_CACHE_DIR`` takes precedence. If the folder is not writable, the cache is
    kept next to the source, else in the cache folder of the user.

    Args:
        folder: The folder, created on demand, or None to unset it.
    """
    global _cache_folder
    _cache_folder = folder


def _file_state(folder: Path) -> tuple[tuple[str, int, int], ...]:
    """Return path, modification time and size of all Python files below ``folder``."""
    state = []
    for path in sorted(folder.rglob("*.py")):
        stat = path.stat()
        state.append((path.relative_to(folder).as_posix(), stat.st_mtime_ns, stat.st_size))
    return tuple(state)


@dataclass(frozen=True)
class _Sources:
    """The sources when they were read.

    Attributes:
        folder: Folder of the sources.
        state: Path, modification time and size of the files.
        digest: Digest of the files and the versions compiled code depends on. All Python
            files count: constants and functions may come from any module.
    """

    folder: Path
    state: tuple[tuple[str, int, int], ...]
    digest: str

    @classmethod
    def read(cls, folder: Path) -> "_Sources":
        """Read the sources below ``folder``."""
        # Before the contents: a change while reading shows up as a changed state.
        state = _file_state(folder)
        versions = (platform.python_version(), numba.__version__, np.__version__)
        digest = hashlib.sha256(repr(versions).encode())
        for name, _, _ in state:
            content = (folder / name).read_bytes()
            digest.update(f"{name}:{len(content)}:".encode())
            digest.update(content)
        return cls(folder, state, digest.hexdigest()[:16])

    def changed(self) -> bool:
        """Return whether a file changed, appeared or disappeared since the reading."""
        return _file_state(self.folder) != self.state


def _read_sources(folder: Path) -> Optional[_Sources]:
    """Read the sources, None if that fails, e.g. while they are being replaced."""
    try:
        return _Sources.read(folder)
    except OSError as error:
        logger.warning(
            "Cannot read the EOS sources ({}: {}). Compiled functions are not cached until EOS "
            "is restarted.",
            type(error).__name__,
            error,
        )
        return None


# The sources on import. None: nothing is cached.
_sources = _read_sources(Path(__file__).resolve().parents[2])


def _source_digest() -> str:
    """Return the digest of the sources on import.

    Raises:
        RuntimeError: If they could not be read. Then no cache is opened.
    """
    if _sources is None:
        raise RuntimeError("the EOS sources could not be read on import")
    return _sources.digest


class _SourceFolder:
    """Keep the caches of different sources in separate folders.

    For locations that outlive an update. The cached code of two EOS versions never shares a
    file, also if both run at the same time or a write fails halfway.
    """

    def get_cache_path(self) -> str:
        """Return the folder of numba's locator with a subfolder for the current sources."""
        base = super().get_cache_path()  # type: ignore[misc]
        return str(Path(base) / f"eos-{_source_digest()}")


class _UserProvidedLocator(_SourceFolder, UserProvidedCacheLocator):
    """Cache in the folder given by ``NUMBA_CACHE_DIR``."""


class _EosFolderLocator(_SourceFolder, InTreeCacheLocator):
    """Cache in the folder set by ``set_cache_folder``."""

    def __init__(self, py_func: Any, py_file: str) -> None:
        super().__init__(py_func, py_file)
        self._cache_path = os.path.join(
            str(_cache_folder), self.get_suitable_cache_subpath(py_file)
        )

    @classmethod
    def from_function(cls, py_func: Any, py_file: str) -> Any:
        """Return the locator, None if no folder is set or it is not writable."""
        return None if _cache_folder is None else super().from_function(py_func, py_file)


class _UserWideLocator(_SourceFolder, UserWideCacheLocator):
    """Cache in the cache folder of the user."""


class _InTreeLocator(InTreeCacheLocator):
    """Cache next to the source file, e.g. in a development checkout.

    The digest is part of the stamp numba checks instead of the folder name, so a checkout
    does not collect a cache for every edit.
    """

    def get_source_stamp(self) -> Any:
        """Return numba's stamp of the source file together with the digest."""
        return (super().get_source_stamp(), _source_digest())


class _CacheImpl(CompileResultCacheImpl):
    """Numba's cache, tied to the EOS sources."""

    # Numba's order, with the EOS folder and without the ones for notebooks and ZIP archives.
    _locator_classes = [
        _UserProvidedLocator,
        _EosFolderLocator,
        _InTreeLocator,
        _UserWideLocator,
    ]


class _FunctionCache(FunctionCache):
    """Numba's cache of one function, with the locations of ``_CacheImpl``."""

    _impl_class = _CacheImpl


def _log_problem(action: str, function: Callable[..., Any], error: Exception) -> None:
    """Log a cache problem, the first one of the process as a warning."""
    global _warned
    logger.log(
        "DEBUG" if _warned else "WARNING",
        "Cannot {} the compile cache of {}: {}: {}. Optimization works without it. Functions "
        "that are not cached are compiled again after a restart.",
        action,
        function.__qualname__,
        type(error).__name__,
        error,
    )
    _warned = True


class _OptionalCache(NullCache):
    """Cache of one function, opened on its first compilation. Its failures are only logged.

    numba calls the methods while it holds its compiler lock.
    """

    def __init__(self, function: Callable[..., Any]) -> None:
        self._function = function
        self._opened = False
        self._cache: Optional[Any] = None

    def _open(self) -> Optional[Any]:
        """Return the cache, None if no folder is writable."""
        if not self._opened:
            self._opened = True
            if _sources is None:  # Logged on import
                return None
            try:
                cache = _FunctionCache(self._function)
                if _sources.changed():
                    raise RuntimeError("the EOS sources changed since the start, restart EOS")
                self._cache = cache
            except Exception as error:
                _log_problem("create", self._function, error)
        return self._cache

    @property
    def cache_path(self) -> Optional[str]:
        """Folder of the cache, None before the first compilation or without a cache."""
        return None if self._cache is None else self._cache.cache_path

    def load_overload(self, sig: Any, target_context: Any) -> Any:
        """Return the cached code of a signature, None to compile it."""
        cache = self._open()
        if cache is None:
            return None
        try:
            return cache.load_overload(sig, target_context)
        except Exception as error:
            _log_problem("read", self._function, error)
            # A damaged index would also keep the new code from being saved.
            self.flush()
            return None

    def save_overload(self, sig: Any, data: Any) -> None:
        """Save the compiled code of a signature."""
        cache = self._open()
        if cache is None:
            return
        try:
            cache.save_overload(sig, data)
        except Exception as error:
            _log_problem("write", self._function, error)
            # numba writes the index first: it may name a data file that was not written.
            self.flush()

    def flush(self) -> None:
        """Forget the cached code of the function, if possible."""
        cache = self._open()
        if cache is not None:
            with contextlib.suppress(Exception):
                cache.flush()


def njit(function: F) -> F:
    """Compile ``function`` with numba in nopython mode, cached between runs if possible."""
    compiled: Any = numba.njit(nogil=True)(function)
    if compiled is not function:  # NUMBA_DISABLE_JIT=1 returns the function itself.
        # What numba's enable_caching() does, with a cache that is opened later.
        compiled._cache = _OptionalCache(function)
    return cast(F, compiled)
