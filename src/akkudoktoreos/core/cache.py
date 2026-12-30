"""In-memory and file caching.

Decorators and classes for caching results of computations,
both in memory (using an LRU cache) and in temporary files. It also includes
mechanisms for managing cache file expiration and retrieval.
"""

import contextlib
import functools
import hashlib
import inspect
import json
import os
import pickle
import tempfile
import threading
import types
from pathlib import Path
from typing import (
    IO,
    Any,
    Callable,
    ClassVar,
    Dict,
    List,
    Literal,
    Optional,
    ParamSpec,
    TypeVar,
    cast,
)

import cachebox
from loguru import logger
from pydantic import Field

from akkudoktoreos.core.coreabc import ConfigMixin, SingletonMixin
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    Duration,
    compare_datetimes,
    to_datetime,
    to_duration,
)

# ---------------------------------
# In-Memory Caching Functionality
# ---------------------------------

# Define a type variable for methods and functions
Param = ParamSpec("Param")
RetType = TypeVar("RetType")


def _get_func_code_hash(func: Callable[..., Any]) -> str:
    """Return a hash that identifies a function's behaviour for the file cache.

    Covers what decides the result besides the call arguments: the function's
    qualified name, its compiled code (bytecode, referenced names and
    constants, including nested functions), its default values and the values
    it captures from an enclosing function. Wrappers made with
    ``functools.wraps`` are unwrapped first.

    The hash is the same in every process as long as the code is unchanged, so
    the file cache keeps hitting across restarts. It changes when the Python
    minor version changes the bytecode, which invalidates cache entries once.
    Values whose ``repr()`` contains a memory address (e.g. an object without a
    custom ``__repr__`` used as a default) make the hash process specific.

    Args:
        func: The decorated function.

    Returns:
        The hexadecimal MD5 digest.
    """
    func = inspect.unwrap(func)
    digest = hashlib.md5(usedforsecurity=False)
    digest.update(f"{func.__module__}.{func.__qualname__}".encode("utf-8"))
    _update_value_digest(digest, func.__defaults__)
    _update_value_digest(digest, func.__kwdefaults__)
    for cell in func.__closure__ or ():
        try:
            value = cell.cell_contents
        except ValueError:
            # Cell of a variable that is not assigned yet.
            value = "<empty cell>"
        _update_value_digest(digest, value)
    _update_code_digest(digest, func.__code__)
    return digest.hexdigest()


def _update_code_digest(digest: Any, code: types.CodeType) -> None:
    """Feed a code object into ``digest`` without process-specific parts.

    Args:
        digest: A ``hashlib`` hash object.
        code: The code object.
    """
    digest.update(code.co_code)
    # Names of called functions, attributes and globals; co_code only indexes them.
    digest.update(repr(code.co_names).encode("utf-8"))
    for const in code.co_consts:
        _update_value_digest(digest, const)


def _update_value_digest(digest: Any, value: Any) -> None:
    """Feed a constant, default or captured value into ``digest`` reproducibly.

    Args:
        digest: A ``hashlib`` hash object.
        value: The value.
    """
    if isinstance(value, types.CodeType):
        # repr() of a code object contains its memory address.
        _update_code_digest(digest, value)
    elif isinstance(value, types.FunctionType):
        # E.g. a function captured from the enclosing scope; its repr() has an address.
        digest.update(f"{value.__module__}.{value.__qualname__}".encode("utf-8"))
        _update_code_digest(digest, value.__code__)
    elif isinstance(value, (frozenset, set)):
        # Iteration order of a set of str depends on the hash seed.
        digest.update(repr(sorted(map(repr, value))).encode("utf-8"))
    elif isinstance(value, tuple):
        digest.update(b"(")
        for item in value:
            _update_value_digest(digest, item)
        digest.update(b")")
    elif isinstance(value, dict):
        digest.update(b"{")
        for key in sorted(value, key=repr):
            digest.update(repr(key).encode("utf-8"))
            _update_value_digest(digest, value[key])
        digest.update(b"}")
    else:
        digest.update(repr(value).encode("utf-8"))


def cache_energy_management_store_callback(event: int, key: Any, value: Any) -> None:
    """Callback function for CacheEnergyManagementStore."""
    CacheEnergyManagementStore.last_event = event
    CacheEnergyManagementStore.last_key = key
    CacheEnergyManagementStore.last_value = value
    if event == cachebox.EVENT_MISS:
        CacheEnergyManagementStore.miss_count += 1
    elif event == cachebox.EVENT_HIT:
        CacheEnergyManagementStore.hit_count += 1
    else:
        # unreachable code
        raise NotImplementedError


class CacheEnergyManagementStore(SingletonMixin):
    """Singleton-based in-memory LRU (Least Recently Used) cache.

    This cache is shared across the application to store results of decorated
    methods or functions during energy management runs.

    Energy management tasks shall clear the cache at the start of the energy management
    task.

    The cache uses an LRU eviction strategy, storing up to 100 items, with the oldest
    items being evicted once the cache reaches its capacity.
    """

    cache: ClassVar[cachebox.LRUCache] = cachebox.LRUCache(maxsize=100, iterable=None, capacity=100)
    last_event: ClassVar[Optional[int]] = None
    last_key: ClassVar[Any] = None
    last_value: ClassVar[Any] = None
    hit_count: ClassVar[int] = 0
    miss_count: ClassVar[int] = 0
    # Counts clear() calls. Callers that keep their own per-run cache compare
    # it to drop their entries together with this store.
    generation: ClassVar[int] = 0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the `CacheEnergyManagementStore` instance with default parameters.

        The cache uses an LRU eviction strategy with a maximum size of 100 items.
        This cache is a singleton, meaning only one instance will exist throughout
        the application lifecycle.

        Example:
            .. code-block:: python

                cache = CacheEnergyManagementStore()

        """
        if hasattr(self, "_initialized"):
            return
        super().__init__(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        """Propagates method calls to the cache object.

        This method allows you to call methods on the underlying cache object,
        and it will delegate the call to the cache's corresponding method.

        Args:
            name (str): The name of the method being called.

        Returns:
            Callable: A method bound to the cache object.

        Raises:
            AttributeError: If the cache object does not have the requested method.

        Example:
            .. code-block:: python

                result = cache.get("key")

        """
        # This will return a method of the target cache, or raise an AttributeError
        target_attr = getattr(self.cache, name)
        if callable(target_attr):
            return target_attr
        else:
            return target_attr

    def __getitem__(self, key: Any) -> Any:
        """Retrieves an item from the cache by its key.

        Args:
            key (Any): The key used for subscripting to retrieve an item.

        Returns:
            Any: The value corresponding to the key in the cache.

        Raises:
            KeyError: If the key does not exist in the cache.

        Example:
            .. code-block:: python

                value = cache["user_data"]

        """
        return CacheEnergyManagementStore.cache[key]

    def __setitem__(self, key: Any, value: Any) -> None:
        """Stores an item in the cache.

        Args:
            key (Any): The key used to store the item in the cache.
            value (Any): The value to store.

        Example:
            .. code-block:: python

                cache["user_data"] = {"name": "Alice", "age": 30}

        """
        CacheEnergyManagementStore.cache[key] = value

    def __len__(self) -> int:
        """Returns the number of items in the cache."""
        return len(CacheEnergyManagementStore.cache)

    def __repr__(self) -> str:
        """Provides a string representation of the CacheEnergyManagementStore object."""
        return repr(CacheEnergyManagementStore.cache)

    def clear(self) -> None:
        """Clears the cache, removing all stored items.

        This method propagates the `clear` method call to the underlying cache object,
        ensuring that the cache is emptied when necessary (e.g., at the end of the energy
        management system run).

        Example:
            .. code-block:: python

                cache.clear()

        """
        if hasattr(self.cache, "clear") and callable(getattr(self.cache, "clear")):
            CacheEnergyManagementStore.cache.clear()
            CacheEnergyManagementStore.generation += 1
            CacheEnergyManagementStore.last_event = None
            CacheEnergyManagementStore.last_key = None
            CacheEnergyManagementStore.last_value = None
            CacheEnergyManagementStore.miss_count = 0
            CacheEnergyManagementStore.hit_count = 0
        else:
            raise AttributeError(f"'{self.cache.__class__.__name__}' object has no method 'clear'")


def cache_energy_management(
    func: Callable[Param, RetType],
) -> Callable[Param, RetType]:
    """Decorator for in memory caching the result of a callable.

    This decorator caches the method or function's result in `CacheEnergyManagementStore`,
    ensuring that subsequent calls with the same arguments return the cached result until the
    next energy management start.

    Args:
        func (Callable): The function or method to be decorated.

    Returns:
        Callable: The wrapped function with caching functionality.

    Example:
        .. code-block:: python

            @cache_energy_management
            def expensive_function(param: str) -> str:
                # Perform expensive computation
                return f"Computed {param}"

    """

    @functools.wraps(func)
    def wrapper(*args: Param.args, **kwargs: Param.kwargs) -> RetType:
        return func(*args, **kwargs)

    cached_wrapper = cachebox.cached(
        cache=CacheEnergyManagementStore().cache,
        # This store is shared by all decorated callables, including methods
        # on the same instance. Arguments alone cannot identify their results.
        key_maker=lambda *args, **kwargs: cachebox.make_key(func, *args, **kwargs),
        callback=cache_energy_management_store_callback,
    )(wrapper)

    return cast(Callable[Param, RetType], cached_wrapper)


# ---------------------------------
# Cache File Management
# ---------------------------------


def cache_clear(clear_all: Optional[bool] = None) -> None:
    """Cleanup expired cache files."""
    if clear_all:
        CacheFileStore().clear(clear_all=True)
    else:
        CacheFileStore().clear(before_datetime=to_datetime())
    # Without its entry in the saved store, a cache file is never removed after a hard stop.
    CacheFileStore().save_store()


def cache_load() -> dict:
    """Load cache from cachefilestore.json."""
    return CacheFileStore().load_store()


def cache_save() -> dict:
    """Save cache to cachefilestore.json."""
    return CacheFileStore().save_store()


class CacheFileRecord(PydanticBaseModel):
    cache_file: Any = Field(
        ..., json_schema_extra={"description": "File descriptor of the cache file."}
    )
    until_datetime: DateTime = Field(
        ..., json_schema_extra={"description": "Datetime until the cache file is valid."}
    )
    ttl_duration: Optional[Duration] = Field(
        default=None, json_schema_extra={"description": "Duration the cache file is valid."}
    )


class CacheFileStore(ConfigMixin, SingletonMixin):
    """A key-value store that manages file-like tempfile objects to be used as cache files.

    Cache files are associated with a date. If no date is specified, the cache files are
    associated with the current date by default. The class provides methods to create
    new cache files, retrieve existing ones, delete specific files, and clear all cache
    entries.

    CacheFileStore is a thread-safe singleton. Only one store instance will ever be created.

    Attributes:
        store (dict): A dictionary that holds the in-memory cache file objects
                      with their associated keys and dates.

    Example:
        .. code-block:: python

            cache_store = CacheFileStore()
            cache_store.create('example_file')
            cache_file = cache_store.get('example_file')
            cache_file.write('Some data')
            cache_file.seek(0)
            print(cache_file.read())  # Output: 'Some data'

    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the CacheFileStore instance.

        This constructor sets up an empty key-value store (a dictionary) where each key
        corresponds to a cache file that is associated with a given key and an optional date.
        """
        if hasattr(self, "_initialized"):
            return
        self._store: Dict[str, CacheFileRecord] = {}
        self._store_lock = threading.RLock()
        super().__init__(*args, **kwargs)

    def _store_file(self) -> Optional[Path]:
        """Get file to store the cache."""
        try:
            return self.config.cache.path().joinpath("cachefilestore.json")
        except Exception:
            logger.error("Path for cache files missing. Please configure!")
        return None

    def _until_datetime_by_options(
        self,
        until_date: Optional[Any] = None,
        until_datetime: Optional[Any] = None,
        with_ttl: Optional[Any] = None,
    ) -> tuple[DateTime, Optional[Duration]]:
        """Get until_datetime and ttl_duration from the given options."""
        ttl_duration = None
        if until_datetime:
            until_datetime = to_datetime(until_datetime)
        elif with_ttl:
            ttl_duration = to_duration(with_ttl)
            until_datetime = to_datetime() + ttl_duration
        elif until_date:
            until_datetime = to_datetime(until_date).end_of("day")
        else:
            # end of today
            until_datetime = to_datetime().end_of("day")
        return (until_datetime, ttl_duration)

    def _generate_cache_file_key(
        self,
        key: str,
        until_date: Optional[Any] = None,
        until_datetime: Optional[Any] = None,
        with_ttl: Optional[Any] = None,
    ) -> tuple[str, DateTime, Optional[Duration]]:
        """Generates a unique cache file key based on the key and date.

        The cache file key is a combination of the input key and the date (if provided),
        hashed using SHA-256 to ensure uniqueness.

        Args:
            key (str): The key that identifies the cache file.
            until_datetime (Optional[DateTime]): The datetime
                until the cache file is valid. The default is the current date at maximum time
                (23:59:59).

        Returns:
            A tuple of:
                str: A hashed string that serves as the unique identifier for the cache file.
                datetime: The datetime until the the cache file is valid.
                Optional[ttl_duration]: Duration for ttl control.
        """
        until_datetime_dt, ttl_duration = self._until_datetime_by_options(
            until_date, until_datetime, with_ttl
        )
        if ttl_duration:
            # We need a special key for with_ttl, only encoding the with_ttl
            key_datetime = ttl_duration.in_words()
        else:
            key_datetime = to_datetime(until_datetime_dt, as_string="UTC")
        cache_key = hashlib.sha256(f"{key}{key_datetime}".encode("utf-8")).hexdigest()
        return (f"{cache_key}", until_datetime_dt, ttl_duration)

    def _get_file_path(self, file_obj: IO[bytes]) -> Optional[str]:
        """Retrieve the file path from a file-like object.

        Args:
            file_obj: A file-like object (e.g., an instance of
                NamedTemporaryFile, BytesIO, StringIO) from which to retrieve the
                file path.

        Returns:
            str or None: The file path if available, or None if the file-like
            object does not provide a file path.
        """
        file_path = None
        if hasattr(file_obj, "name"):
            file_path = file_obj.name  # Get the file path from the cache file object
        return file_path

    def _is_valid_cache_item(
        self,
        cache_item: CacheFileRecord,
        until_datetime: Optional[DateTime] = None,
        at_datetime: Optional[DateTime] = None,
        before_datetime: Optional[DateTime] = None,
    ) -> bool:
        if (
            (until_datetime and until_datetime == cache_item.until_datetime)
            or (at_datetime and at_datetime <= cache_item.until_datetime)
            or (before_datetime and cache_item.until_datetime < before_datetime)
        ):
            return True
        return False

    def _search(
        self,
        key: str,
        until_datetime: Optional[Any] = None,
        at_datetime: Optional[Any] = None,
        before_datetime: Optional[Any] = None,
        ttl_duration: Optional[Any] = None,
    ) -> tuple[str, Optional[CacheFileRecord]]:
        """Searches for a cached item that matches the key and falls within the datetime range.

        This method looks for a cache item with a key that matches the given `key`, and whose associated
        datetime (`cache_file_datetime`) falls on or after the `at_datetime`. If both conditions are met,
        it returns the cache item. Otherwise, it returns `None`.

        Args:
            key (str): The key to identify the cache item.
            until_date (Optional[Any]): The date
                until the cache file is valid. Time of day is set to maximum time (23:59:59).
            at_datetime (Optional[Any]): The datetime to compare with the cache item's datetime.
            before_datetime (Optional[Any]): The datetime to compare the cache item's datetime to be before.

        Returns:
            tuple[str, Optional[CacheFileRecord]]: Returns the cache_file_key, cache file record if found, otherwise returns `None`.
        """
        # Convert input to datetime if they are not None
        if ttl_duration is not None:
            # TTL duration - use current datetime
            if until_datetime or at_datetime or before_datetime:
                raise NotImplementedError(
                    f"Search with ttl_duration and datetime filter until:{until_datetime}, at:{at_datetime}, before:{before_datetime} is not implemented"
                )
            at_datetime = to_datetime()
        else:
            if until_datetime is not None:
                until_datetime = to_datetime(until_datetime)
            if at_datetime is not None:
                at_datetime = to_datetime(at_datetime)
            if before_datetime is not None:
                before_datetime = to_datetime(before_datetime)
            if until_datetime is None and at_datetime is None and before_datetime is None:
                at_datetime = to_datetime().end_of("day")

        for cache_file_key, cache_item in self._store.items():
            # Check if the cache file datetime matches the given criteria
            if self._is_valid_cache_item(
                cache_item,
                until_datetime=until_datetime,
                at_datetime=at_datetime,
                before_datetime=before_datetime,
            ):
                # This cache file is within the given datetime range
                # Generate a cache file key based on the given key and the cache file datetime
                if cache_item.ttl_duration:
                    generated_key, _until_dt, _ttl_duration = self._generate_cache_file_key(
                        key, with_ttl=cache_item.ttl_duration
                    )
                else:
                    generated_key, _until_dt, _ttl_duration = self._generate_cache_file_key(
                        key, until_datetime=cache_item.until_datetime
                    )

                logger.debug(
                    f"Search: ttl:{ttl_duration}, until:{until_datetime}, at:{at_datetime}, before:{before_datetime} -> hit: {generated_key == cache_file_key}"
                )

                if generated_key == cache_file_key:
                    # The key matches, return the cache item
                    return (cache_file_key, cache_item)

        # Return None if no matching cache item is found
        return ("<not found>", None)

    def create(
        self,
        key: str,
        until_date: Optional[Any] = None,
        until_datetime: Optional[Any] = None,
        with_ttl: Optional[Any] = None,
        mode: str = "wb+",
        delete: bool = False,
        suffix: Optional[str] = None,
    ) -> IO[bytes]:
        """Creates a new file-like tempfile object associated with the given key.

        If a cache file with the given key and valid timedate already exists, the existing file is
        returned, valid for the given time from now on. Otherwise, a new tempfile object is created and stored in the key-value store.

        Args:
            key (str): The key to store the cache file under.
            until_date (Optional[Any]): The date
                until the cache file is valid. Time of day is set to maximum time (23:59:59).
            until_datetime (Optional[Any]): The datetime
                until the cache file is valid. Time of day is set to maximum time (23:59:59) if not
                provided.
            with_ttl (Optional[Any]): The time to live that the cache file is valid. Time starts now.
            mode (str, optional): The mode in which the tempfile is opened
                (e.g., 'w+', 'r+', 'wb+'). Defaults to 'wb+'.
            delete (bool, optional): Whether to delete the file after it is closed.
                Defaults to False (keeps the file).
            suffix (str, optional): The suffix for the cache file (e.g., '.txt', '.log').
                Defaults to None.

        Returns:
            file_obj: A file-like object representing the cache file.

        Example:
            .. code-block:: python

                cache_file = cache_store.create('example_file', suffix='.txt')
                cache_file.write('Some cached data')
                cache_file.seek(0)
                print(cache_file.read())  # Output: 'Some cached data'

        """
        cache_file_key, until_datetime_dt, ttl_duration = self._generate_cache_file_key(
            key, until_datetime=until_datetime, until_date=until_date, with_ttl=with_ttl
        )
        with self._store_lock:  # Synchronize access to _store
            if (cache_item := self._store.get(cache_file_key)) is not None:
                # File already available
                cache_file_obj = cache_item.cache_file
                # The caller writes new data, so the time to live starts again.
                cache_item.until_datetime = until_datetime_dt
                cache_item.ttl_duration = ttl_duration
            else:
                # Create cache file
                store_file = self._store_file()
                if store_file:
                    store_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_file_obj = tempfile.NamedTemporaryFile(
                        mode=mode, delete=delete, suffix=suffix, dir=store_file.parent
                    )
                else:
                    # Cache storage not configured, use temporary path
                    cache_file_obj = tempfile.NamedTemporaryFile(
                        mode=mode, delete=delete, suffix=suffix
                    )
                self._store[cache_file_key] = CacheFileRecord(
                    cache_file=cache_file_obj,
                    until_datetime=until_datetime_dt,
                    ttl_duration=ttl_duration,
                )
            cache_file_obj.seek(0)
            return cache_file_obj

    def set(
        self,
        key: str,
        file_obj: IO[bytes],
        until_date: Optional[Any] = None,
        until_datetime: Optional[Any] = None,
        with_ttl: Optional[Any] = None,
    ) -> None:
        """Stores a file-like object in the cache under the specified key and date.

        This method allows you to manually set a file-like object into the cache with a specific key
        and optional date.

        Args:
            key (str): The key to store the file object under.
            file_obj: The file-like object.
            until_date (Optional[Any]): The date
                until the cache file is valid. Time of day is set to maximum time (23:59:59).
            until_datetime (Optional[Any]): The datetime
                until the cache file is valid. Time of day is set to maximum time (23:59:59) if not
                provided.
            with_ttl (Optional[Any]): The time to live that the cache file is valid. Time starts now.

        Raises:
            ValueError: If the key is already in store.

        Example:
            .. code-block:: python

                cache_store.set('example_file', io.BytesIO(b'Some binary data'))

        """
        cache_file_key, until_datetime_dt, ttl_duration = self._generate_cache_file_key(
            key, until_datetime=until_datetime, until_date=until_date, with_ttl=with_ttl
        )
        with self._store_lock:  # Synchronize access to _store
            if cache_file_key in self._store:
                if ttl_duration:
                    # Special with_ttl case
                    if compare_datetimes(
                        self._store[cache_file_key].until_datetime, to_datetime()
                    ).lt:
                        # File is outdated - replace by new file
                        self.delete(key=cache_file_key)
                    else:
                        raise ValueError(f"Key already in store: `{key}`.")
                else:
                    raise ValueError(f"Key already in store: `{key}`.")

            self._store[cache_file_key] = CacheFileRecord(
                cache_file=file_obj, until_datetime=until_datetime_dt, ttl_duration=ttl_duration
            )

    def get(
        self,
        key: str,
        until_date: Optional[Any] = None,
        until_datetime: Optional[Any] = None,
        at_datetime: Optional[Any] = None,
        before_datetime: Optional[Any] = None,
        ttl_duration: Optional[Any] = None,
    ) -> Optional[IO[bytes]]:
        """Retrieves the cache file associated with the given key and validity datetime.

        If no cache file is found for the provided key and datetime, the method returns None.
        The retrieved file is a file-like object that can be read from or written to.

        Args:
            key (str): The key to retrieve the cache file for.
            until_date (Optional[Any]): The date
                until the cache file is valid. Time of day is set to maximum time (23:59:59).
            until_datetime (Optional[Any]): The datetime
                until the cache file is valid. Time of day is set to maximum time (23:59:59) if not
                provided.
            at_datetime (Optional[Any]): The datetime the
                cache file shall be valid at. Time of day is set to maximum time (23:59:59) if not
                provided. Defaults to the current datetime if None is provided.
            before_datetime (Optional[Any]): The datetime
                to compare the cache files datetime to be before.
            ttl_duration (Optional[Any]): The time to live to compare the cache files time to live
                to be equal.

        Returns:
            file_obj: The file-like cache object, or None if no file is found.

        Example:
            .. code-block:: python

                cache_file = cache_store.get('example_file')
                if cache_file:
                    cache_file.seek(0)
                    print(cache_file.read())  # Output: Cached data (if exists)

        """
        if until_datetime or until_date:
            until_datetime, _ttl_duration = self._until_datetime_by_options(
                until_datetime=until_datetime, until_date=until_date
            )
        with self._store_lock:  # Synchronize access to _store
            _cache_file_key, search_item = self._search(
                key,
                until_datetime=until_datetime,
                at_datetime=at_datetime,
                before_datetime=before_datetime,
                ttl_duration=ttl_duration,
            )
            if search_item is None:
                return None
            return search_item.cache_file

    def delete(
        self,
        key: str,
        until_date: Optional[Any] = None,
        until_datetime: Optional[Any] = None,
        before_datetime: Optional[Any] = None,
    ) -> None:
        """Deletes the cache file associated with the given key and datetime.

        This method removes the cache file from the store.

        Args:
            key (str): The key of the cache file to delete.
            until_date (Optional[Any]): The date
                until the cache file is valid. Time of day is set to maximum time (23:59:59).
            until_datetime (Optional[Any]): The datetime
                until the cache file is valid. Time of day is set to maximum time (23:59:59) if not
                provided.
            before_datetime (Optional[Any]): The datetime
                the cache file shall become or be invalid at. Time of day is set to maximum time
                (23:59:59) if not provided. Defaults to tommorow start of day.
        """
        if until_datetime or until_date:
            until_datetime, _ttl_duration = self._until_datetime_by_options(
                until_datetime=until_datetime, until_date=until_date
            )
        elif before_datetime:
            before_datetime = to_datetime(before_datetime)
        else:
            # Make before_datetime tommorow at start of day
            before_datetime = to_datetime().add(days=1).start_of("day")

        with self._store_lock:  # Synchronize access to _store
            cache_file_key, search_item = self._search(
                key, until_datetime=until_datetime, before_datetime=before_datetime
            )
            if search_item:
                file_path = self._get_file_path(search_item.cache_file)
                if file_path is None:
                    logger.warning(
                        f"The cache file with key '{cache_file_key}' is an in memory "
                        f"file object. Will only delete store entry but not file."
                    )
                    self._store.pop(cache_file_key)
                    return
                # Get the file path from the cache file object
                file_path = search_item.cache_file.name
                del self._store[cache_file_key]
                try:
                    # Windows cannot unlink a file while the store still holds it open.
                    search_item.cache_file.close()
                except OSError as e:
                    # A failed flush still releases the handle; remove the file anyway.
                    logger.error(f"Error closing cache file {file_path}: {e}")
                try:
                    if file_path and os.path.exists(file_path):
                        os.remove(file_path)
                        logger.debug(f"Deleted cache file: {file_path}")
                except OSError as e:
                    logger.error(f"Error deleting cache file {file_path}: {e}")

    def clear(
        self,
        clear_all: Optional[bool] = None,
        before_datetime: Optional[Any] = None,
    ) -> None:
        """Deletes all cache files or those expiring before `before_datetime`.

        Args:
            clear_all (bool, optional): Delete all cache files. Default is False.
            before_datetime (Optional[Any]): The
                threshold date. Cache files that are only valid before this date will be deleted.
                The default datetime is beginning of today.

        Raises:
            OSError: If there's an error during file deletion.
        """
        if clear_all:
            # Without entries there is nothing to hold (see `key_context_hold`).
            # Suppressed: clear_all also runs on __del__, possibly at interpreter exit.
            with contextlib.suppress(Exception), _key_context_lock:
                _key_context_states.clear()
        # Some weired logic to prevent calling to_datetime on clear_all.
        # Clear_all may be set on __del__. At this time some info for to_datetime will
        # not be available anymore.
        if not clear_all:
            if before_datetime is None:
                before_datetime = to_datetime().start_of("day")
            else:
                before_datetime = to_datetime(before_datetime)

        with self._store_lock:  # Synchronize access to _store
            delete_keys = []  # List of keys to delete, prevent deleting when traversing the store

            for cache_file_key, cache_item in self._store.items():
                # Some weired logic to prevent calling to_datetime on clear_all.
                # Clear_all may be set on __del__. At this time some info for to_datetime will
                # not be available anymore.
                if clear_all:
                    clear_file = True
                else:
                    # Initialized above when clear_all is false; should never raise.
                    if before_datetime is None:
                        raise AssertionError("Cache expiry threshold is not initialized")
                    clear_file = compare_datetimes(cache_item.until_datetime, before_datetime).lt

                if clear_file:
                    # We have to clear this cache file
                    delete_keys.append(cache_file_key)

                    file_path = self._get_file_path(cache_item.cache_file)

                    if file_path is None:
                        # In memory file like object
                        logger.warning(
                            f"The cache file with key '{cache_file_key}' is an in memory "
                            f"file object. Will only delete store entry but not file."
                        )
                        continue

                    # Finally remove the file
                    try:
                        # Close first, including files that disappear on close.
                        cache_item.cache_file.close()
                    except OSError as e:
                        # A failed flush still releases the handle; remove the file anyway.
                        logger.error(f"Error closing cache file {file_path}: {e}")
                    try:
                        if not os.path.exists(file_path):
                            # Already deleted
                            logger.debug(f"The cache file '{file_path}' was already deleted.")
                            continue
                        os.remove(file_path)
                        logger.debug(f"Deleted cache file: {file_path}")
                    except OSError as e:
                        logger.error(f"Error deleting cache file {file_path}: {e}")

            for delete_key in delete_keys:
                del self._store[delete_key]

    def current_store(self) -> dict:
        """Current state of the store.

        Returns:
            data (dict): current cache management data.
        """
        with self._store_lock:
            store_current = {}
            for key, record in self._store.items():
                ttl_duration = (
                    record.ttl_duration.total_seconds()
                    if record.ttl_duration
                    else record.ttl_duration
                )
                store_current[key] = {
                    # Convert file-like objects to file paths for serialization
                    "cache_file": self._get_file_path(record.cache_file),
                    "mode": record.cache_file.mode,
                    "until_datetime": to_datetime(record.until_datetime, as_string=True),
                    "ttl_duration": ttl_duration,
                }
            return store_current

    def save_store(self) -> dict:
        """Saves the current state of the store to a file.

        Returns:
            data (dict): cache management data that was saved.
        """
        store_file = self._store_file()
        if store_file is None:
            return {}

        with self._store_lock:
            store_file.parent.mkdir(parents=True, exist_ok=True)
            store_to_save = self.current_store()
            with store_file.open("w", encoding="utf-8", newline="\n") as f:
                try:
                    json.dump(store_to_save, f, indent=4)
                except Exception as e:
                    logger.error(f"Error saving cache file store: {e}")
            return store_to_save

    def load_store(self) -> dict:
        """Loads the state of the store from a file.

        Returns:
            data (dict): cache management data that was loaded.
        """
        store_file = self._store_file()
        if store_file is None:
            return {}

        with self._store_lock:
            store_loaded = {}
            if store_file.exists():
                with store_file.open("r", encoding="utf-8", newline=None) as f:
                    try:
                        store_to_load = json.load(f)
                    except Exception as e:
                        logger.error(
                            f"Error loading cache file store: {e}\n"
                            + f"Deleting the store file {store_file}."
                        )
                        store_file.unlink()
                        return {}
                    for key, record in store_to_load.items():
                        if record is None:
                            continue
                        if key in self._store.keys():
                            # Already available - do not overwrite by record from file
                            continue
                        try:
                            cache_file_obj = open(
                                record["cache_file"], "rb+" if "b" in record["mode"] else "r+"
                            )
                        except Exception as e:
                            cache_file_record = record["cache_file"]
                            logger.warning(f"Can not open cache file '{cache_file_record}': {e}")
                            continue
                        ttl_duration = record["ttl_duration"]
                        if ttl_duration:
                            ttl_duration = to_duration(float(record["ttl_duration"]))
                        self._store[key] = CacheFileRecord(
                            cache_file=cache_file_obj,
                            until_datetime=record["until_datetime"],
                            ttl_duration=ttl_duration,
                        )
                        cache_file_obj.seek(0)
                        # Remember newly loaded
                        store_loaded[key] = record
            return store_loaded


# `cache_in_file(key_context_hold=...)` state per argument key:
# (context hash in use, when it was switched to, last held context hash).
_key_context_states: dict[str, tuple[str, Optional[DateTime], Optional[str]]] = {}
_key_context_lock = threading.Lock()


def _hold_now() -> DateTime:
    """Current time for `cache_in_file(key_context_hold=...)`; tests replace it."""
    return to_datetime()


def cache_in_file(
    ignore_params: List[str] = [],
    force_update: Optional[bool] = None,
    until_date: Optional[Any] = None,
    until_datetime: Optional[Any] = None,
    with_ttl: Optional[Any] = None,
    mode: Literal["w", "w+", "wb", "wb+", "r", "r+", "rb", "rb+"] = "wb+",
    delete: bool = False,
    suffix: Optional[str] = None,
    key_context: Optional[Callable[..., Any]] = None,
    key_context_hold: Optional[Any] = None,
) -> Callable[[Callable[Param, RetType]], Callable[Param, RetType]]:
    """Cache the output of a function into a temporary file.

    This decorator caches the result of a function call in a temporary file. The cache is
    identified by a key derived from the function's input arguments, excluding those specified
    in `ignore_params`. This is useful for caching results of expensive computations while
    avoiding redundant recalculations.

    The cache file is created using `CacheFileStore` and stored with the generated key. If a valid
    cache file exists, it is returned instead of recomputing the result. The cache expiration is
    controlled by the `until_date`, `until_datetime`, `with_ttl`, or `force_update` arguments.

    By default, cache files are pickled to save storage space unless a `suffix` is provided. The
    `mode` parameter allows specifying file modes for reading and writing, and the `delete`
    parameter controls whether the cache file is deleted after use.

    Args:
        ignore_params (List[str], optional):
            List of parameter names to ignore when generating the cache key. Useful for excluding
            non-deterministic or irrelevant inputs, such as timestamps or large constant objects.
        force_update (bool, optional):
            Forces the cache to update, bypassing any existing cached results. If not provided,
            the function will check for a `force_update` argument in the decorated function call.
        until_date (Optional[Any], optional):
            Date until which the cache file is valid. If a date is provided, the time is set to
            the end of the day (23:59:59). If not specified, the function call arguments are checked.
        until_datetime (Optional[Any], optional):
            Datetime until which the cache file is valid. Time of day is set to maximum time
            (23:59:59) if not provided.
        with_ttl (Union[timedelta, str, int, float, None], optional):
            Time-to-live (TTL) for the cache file, starting from the time of caching. Can be
            specified as a `timedelta`, a numeric value (in seconds), or a string.
        mode (Literal["w", "w+", "wb", "wb+", "r", "r+", "rb", "rb+"], optional):
            File mode for opening the cache file. Defaults to "wb+" (write-binary with updates).
        delete (bool, optional):
            If True, deletes the cache file after it is closed. Defaults to False.
        suffix (Optional[str], optional):
            A file suffix (e.g., ".txt" or ".json") for the cache file. Defaults to None. If not
            provided, files are pickled by default.
        key_context (Optional[Callable[..., Any]], optional):
            Called with the arguments of each call; a hash of the ``repr()`` of its result is
            part of the cache key. Use it when the result depends on state the arguments do
            not carry, e.g. a method that builds its request from the configuration of
            ``self``. Defaults to None.
        key_context_hold (Union[timedelta, str, int, float, None], optional):
            Limits how often a change of the `key_context` leads to a new call. After the
            context of a call changed, a later change within this duration keeps using the
            still valid cache entry of the current context instead of calling the function.
            The first change, and any change once the duration passed, applies at once.
            A forced update applies the change at once. Without a valid entry to keep, the
            function is called for the new context. Defaults to None (every change applies
            at once).

    Returns:
        Callable[[Callable[Param, RetType]], Callable[Param, RetType]]:
            A decorated function that caches its result in a temporary file.

    Example:
        .. code-block:: python

            from datetime import date
            @cache_in_file(suffix='.txt')
            def expensive_computation(until_date=None):
                # Perform some expensive computation
                return 'Some large result'

            result = expensive_computation(until_date=date.today())

    Notes:
        - The cache key is based on the function arguments after excluding those in
          `ignore_params`, on a hash of the function's code, defaults and captured
          values (see `_get_func_code_hash`), and on the `key_context`, if given.
        - With `key_context_hold`, a cached result is only ever stored under the context it
          was computed for; holding only reuses an existing entry.
        - The control parameters (`force_update`, `until_date`, `until_datetime`,
          `with_ttl`) are consumed by the wrapper and are not forwarded to the wrapped
          function.
        - Control parameters given at call time apply to that call only. Expiration
          parameters given at call time replace those of the decorator.
        - If several expiration parameters are given, `until_datetime` takes
          precedence over `with_ttl`, which takes precedence over `until_date`.
    """

    def decorator(func: Callable[Param, RetType]) -> Callable[Param, RetType]:
        func_code_hash = _get_func_code_hash(func)
        # Follows functools.wraps wrappers to the signature of the wrapped function.
        func_signature = inspect.signature(func)
        hold = None if key_context_hold is None else to_duration(key_context_hold)

        def held_context(base_key: str, context_hash: str, call_force_update: bool) -> str:
            """Return the context hash to try for this call, see `key_context_hold`.

            The context in use is kept while its hold lasts; the caller falls back to
            `switch_context` if it has no valid cache entry.
            """
            with _key_context_lock:
                state = _key_context_states.get(base_key)
                if state is None:
                    if len(_key_context_states) >= 256:
                        _key_context_states.clear()
                    _key_context_states[base_key] = (context_hash, None, None)
                    return context_hash
                active, switched_at, held = state
                if context_hash == active:
                    if held is not None:
                        _key_context_states[base_key] = (active, switched_at, None)
                    return active
                if (
                    not call_force_update
                    and hold is not None
                    and switched_at is not None
                    and _hold_now() < switched_at + hold
                ):
                    return active
                _key_context_states[base_key] = (context_hash, _hold_now(), None)
                return context_hash

        def switch_context(base_key: str, context_hash: str) -> None:
            """Use `context_hash` from now on; its hold starts now."""
            with _key_context_lock:
                _key_context_states[base_key] = (context_hash, _hold_now(), None)

        def report_held(base_key: str, context_hash: str) -> None:
            """Log once per change that a changed context waits for the hold to end."""
            with _key_context_lock:
                state = _key_context_states.get(base_key)
                if state is None or state[2] == context_hash or state[1] is None:
                    return
                _key_context_states[base_key] = (state[0], state[1], context_hash)
                until = state[1] + hold  # type: ignore[operator]
            logger.info(
                "{}: changed settings apply from {} on; the cached result of the previous "
                "settings is used until then.",
                func.__qualname__,
                to_datetime(until, as_string=True),
            )

        def wrapper(*args: Param.args, **kwargs: Param.kwargs) -> RetType:
            # Control parameters given at call time apply to this call only.
            call_force_update = kwargs.pop("force_update", force_update)
            # In order of precedence: until_datetime > with_ttl > until_date.
            call_expiry = [
                (param, kwargs.pop(param))
                for param in ("until_datetime", "with_ttl", "until_date")
                if param in kwargs
            ]
            if call_expiry:
                # The call's expiry replaces the decorator's; the first given one wins.
                expiry: dict[str, Any] = {
                    "until_datetime": None,
                    "with_ttl": None,
                    "until_date": None,
                }
                param, value = call_expiry[0]
                expiry[param] = value
            else:
                expiry = {
                    "until_datetime": until_datetime,
                    "with_ttl": with_ttl,
                    "until_date": until_date,
                }

            # Create key based on argument names, argument values, and function code
            key = str(_cache_key_arguments(func_signature, args, kwargs, ignore_params))
            key += func_code_hash
            base_key = key
            context_hash = use_hash = ""
            if key_context is not None:
                # State outside the arguments that decides the result, e.g. the
                # configuration a provider builds its request from.
                context = repr(key_context(*args, **kwargs))
                context_hash = hashlib.sha256(context.encode("utf-8")).hexdigest()
                use_hash = context_hash
                if hold is not None:
                    use_hash = held_context(base_key, context_hash, bool(call_force_update))
                key = base_key + use_hash

            result: Optional[RetType | bytes] = None
            # Get cache file that is currently valid
            cache_file = CacheFileStore().get(
                key,
                until_date=expiry["until_date"],
                until_datetime=expiry["until_datetime"],
                ttl_duration=expiry["with_ttl"],
            )
            if use_hash != context_hash:
                if cache_file is None:
                    # Nothing to keep: call for the current context, never store the
                    # result under another one.
                    switch_context(base_key, context_hash)
                    key = base_key + context_hash
                    cache_file = CacheFileStore().get(
                        key,
                        until_date=expiry["until_date"],
                        until_datetime=expiry["until_datetime"],
                        ttl_duration=expiry["with_ttl"],
                    )
                else:
                    report_held(base_key, context_hash)
            if not call_force_update and cache_file is not None:
                # cache file is available
                try:
                    logger.debug("Used cache file for function: " + func.__name__)
                    cache_file.seek(0)
                    if "b" in mode:
                        result = pickle.load(cache_file)  # noqa: S301
                    else:
                        result = cache_file.read()
                except Exception as e:
                    logger.info(f"Read failed: {e}")
                    # Fail gracefully - recreate the cache file in this call
                    call_force_update = True
                    if use_hash != context_hash:
                        # Recreate it for the current context, not the held one.
                        switch_context(base_key, context_hash)
                        key = base_key + context_hash
            if call_force_update or cache_file is None:
                # Otherwise, call the function and save its result to the cache.
                # Call first: a call that raises leaves no empty cache file behind.
                result = func(*args, **kwargs)
                logger.debug("Created cache file for function: " + func.__name__)
                cache_file = CacheFileStore().create(
                    key,
                    mode=mode,
                    delete=delete,
                    suffix=suffix,
                    until_datetime=expiry["until_datetime"],
                    until_date=expiry["until_date"],
                    with_ttl=expiry["with_ttl"],
                )
                try:
                    # Assure we have an empty file
                    cache_file.truncate(0)
                    if "b" in mode:
                        pickle.dump(result, cache_file)
                    else:
                        cache_file.write(result)  # type: ignore[call-overload]
                except Exception as e:
                    logger.info(f"Write failed: {e}")
                    CacheFileStore().delete(key)
            return result  # type: ignore[return-value]

        return wrapper

    return decorator


def _cache_key_arguments(
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    ignore_params: List[str],
) -> dict[str, Any]:
    """Return the call arguments that identify a cache entry.

    Binds the arguments to the function's signature, so positional and keyword
    passing give the same key and ``*args``/``**kwargs`` are included. Defaults
    are not filled in; they are part of the function hash.

    Args:
        signature: Signature of the decorated (unwrapped) function.
        args: Positional call arguments.
        kwargs: Keyword call arguments, without the cache control parameters.
        ignore_params: Parameter names to leave out of the key.

    Returns:
        The arguments by parameter name.
    """
    try:
        arguments = dict(signature.bind_partial(*args, **kwargs).arguments)
    except TypeError:
        # Arguments that do not fit the signature (e.g. a wrapper that adds parameters).
        arguments = {"*args": args, **kwargs}
    var_keyword = next(
        (p.name for p in signature.parameters.values() if p.kind is p.VAR_KEYWORD), None
    )
    if var_keyword in arguments:
        # Copy: the dict collected by **kwargs is the one passed to the function.
        arguments[var_keyword] = dict(arguments[var_keyword])
    for param in ignore_params:
        arguments.pop(param, None)
        if var_keyword in arguments:
            arguments[var_keyword].pop(param, None)
    return arguments
