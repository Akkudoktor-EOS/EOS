"""This module provides functionality to manage and handle configuration for the EOS.

The module including loading, merging, and validating JSON configuration files.
It also provides utility functions for working directory setup and date handling.

Key features:
- Loading and merging configurations from default or custom JSON files
- Validating configurations using Pydantic models
- Managing directory setups for the application
"""

import contextlib
import functools
import json
import math
import os
import shutil
import sys
import tempfile
import threading
from contextlib import contextmanager
from copy import copy, deepcopy
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import (
    Any,
    Callable,
    ClassVar,
    Iterable,
    Iterator,
    NamedTuple,
    Optional,
    Type,
    TypeVar,
    Union,
    cast,
)

import pendulum
import pydantic_settings
from loguru import logger
from platformdirs import user_config_dir, user_data_dir
from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    computed_field,
    field_validator,
    model_validator,
)
from pydantic_core import to_jsonable_python

# settings
from akkudoktoreos.adapter.adapter import AdapterCommonSettings
from akkudoktoreos.config.configabc import (
    ConfigSaveMode,
    SettingsBaseModel,
    is_home_assistant_addon,
    validating_partial_update,
    validating_with,
)
from akkudoktoreos.config.configmigrate import (
    MIGRATION_MAP,
    MigrationError,
    migrate_config_data,
    migrate_config_file,
    migrate_file_data,
    remove_empty,
    settings_file_data,
    unknown_settings,
    write_config_file,
)
from akkudoktoreos.config.configsecrets import ENVIRONMENT_ONLY, overridden_secrets
from akkudoktoreos.config.readiness import hint_pv, is_unused_example
from akkudoktoreos.core.cachesettings import CacheCommonSettings
from akkudoktoreos.core.coreabc import SingletonMixin
from akkudoktoreos.core.database import DatabaseCommonSettings
from akkudoktoreos.core.decorators import classproperty
from akkudoktoreos.core.emsettings import (
    EnergyManagementCommonSettings,
)
from akkudoktoreos.core.logabc import LOGGING_LEVELS
from akkudoktoreos.core.logsettings import LoggingCommonSettings
from akkudoktoreos.core.pydantic import (
    PydanticModelNestedValueMixin,
    deep_merge,
    merge_models,
)
from akkudoktoreos.core.version import __version__
from akkudoktoreos.devices.devices import DEVICE_MAP_GROUPS, DevicesCommonSettings
from akkudoktoreos.devices.settings.formersettings import (
    FORMER_FIELDS,
    FORMER_IMPORT_LIMIT,
    convert_client_devices,
    convert_client_value,
    convert_former_source,
    is_former_version,
    move_former_import_limit,
    uses_direct_marketing,
)
from akkudoktoreos.measurement.measurement import MeasurementCommonSettings
from akkudoktoreos.optimization.optimization import (
    FORMER_PLANNING_FIELDS,
    FORMER_SEARCH_SETTINGS,
    GENETIC0_MEASUREMENT_MAX_AGE_SECONDS,
    OptimizationCommonSettings,
    client_optimization_settings,
    former_planning_values,
    ignore_former_search_setting,
    normalize_optimization_settings,
    planning_setting_path,
)
from akkudoktoreos.prediction.elecfee import ElecFeeCommonSettings
from akkudoktoreos.prediction.elecprice import ElecPriceCommonSettings
from akkudoktoreos.prediction.feedintariff import FeedInTariffCommonSettings
from akkudoktoreos.prediction.load import LoadCommonSettings
from akkudoktoreos.prediction.prediction import PredictionCommonSettings
from akkudoktoreos.prediction.presence import PresenceCommonSettings
from akkudoktoreos.prediction.pvforecast import PVForecastCommonSettings
from akkudoktoreos.prediction.weather import WeatherCommonSettings
from akkudoktoreos.server.dash.dashsettings import EOSdashCommonSettings
from akkudoktoreos.server.rest.cli import cli_argument_parser
from akkudoktoreos.server.server import ServerCommonSettings
from akkudoktoreos.thermal.thermalsettings import ThermalCommonSettings
from akkudoktoreos.utils.datetimeutil import (
    _canonicalize_tz_name,
    to_datetime,
    to_timezone,
)
from akkudoktoreos.utils.utils import UtilsCommonSettings


def get_absolute_path(
    basepath: Optional[Path | str], subpath: Optional[Path | str]
) -> Optional[Path]:
    """Get path based on base path."""
    if isinstance(basepath, str):
        basepath = Path(basepath)
    if subpath is None:
        return basepath

    if isinstance(subpath, str):
        subpath = Path(subpath)
    if subpath.is_absolute():
        return subpath
    if basepath is not None:
        return basepath.joinpath(subpath)
    return None


def default_data_folder_path() -> Path:
    """Provide default data folder path.

    1. From EOS_DATA_DIR env
    2. From EOS_DIR env
    3. From platform specific default path
    4. Current working directory

    Note:
        When running as Home Assistant add-on the path is fixed to /data.
    """
    if is_home_assistant_addon():
        return Path("/data")

    # 1. From EOS_DATA_DIR env
    if env_dir := os.getenv(ConfigEOS.EOS_DATA_DIR):
        try:
            data_dir = Path(env_dir).resolve()
            data_dir.mkdir(parents=True, exist_ok=True)
            return data_dir
        except Exception as e:
            logger.warning(f"Could not setup data folder {data_dir}: {e}")

    # 2. From EOS_DIR env
    if env_dir := os.getenv(ConfigEOS.EOS_DIR):
        try:
            data_dir = Path(env_dir).resolve()
            data_dir.mkdir(parents=True, exist_ok=True)
            return data_dir
        except Exception as e:
            logger.warning(f"Could not setup data folder {data_dir}: {e}")

    # 3. From platform specific default path
    try:
        data_dir = Path(user_data_dir(ConfigEOS.APP_NAME, ConfigEOS.APP_AUTHOR))
        if data_dir is not None:
            data_dir.mkdir(parents=True, exist_ok=True)
            return data_dir
    except Exception as e:
        logger.warning(f"Could not setup data folder {data_dir}: {e}")

    # 4. Current working directory
    return Path.cwd()


_INCOMPLETE_SETTINGS = "The settings are incomplete, set the whole list or group."


def _is_incomplete(item: Any) -> bool:
    """Return whether an item is a model without one of its required values."""
    return isinstance(item, BaseModel) and any(
        field.is_required() and name not in item.__dict__
        for name, field in type(item).model_fields.items()
    )


def _is_another_kind(error: ValidationError) -> bool:
    """Return whether an update was refused because it is for another kind of the model."""
    return any(
        detail["type"] in ("literal_error", "extra_forbidden")
        for detail in error.errors(include_url=False, include_context=False, include_input=False)
    )


def _merge_settings(settings: Any, update: Any) -> Any:
    """Merge an update into the runtime settings, like deep_merge(), but also into models.

    After a whole group was set, e.g. ``devices/batteries``, its members are models. They replace
    the members of lower settings sources as a whole. An update changes only the fields it names.
    The result stays a model, so replaced values of lower sources do not come back.

    Args:
        settings (Any): The runtime settings, not changed.
        update (Any): The update at the same level.

    Returns:
        Any: The merged settings.

    Raises:
        ValidationError: If the update is not valid for a model.
    """
    if isinstance(update, dict) and isinstance(settings, BaseModel):
        # A value set below a nested model that was not sent itself is not part of the set fields.
        changed = settings.model_dump(exclude_defaults=True, exclude_computed_fields=True)
        try:
            return type(settings).model_validate(
                deep_merge(changed, merge_models(settings, update))
            )
        except ValidationError as e:
            # A settings model has no kinds itself, but may contain a model that has. Replacing it,
            # e.g. a whole thermal zone, would lose its other settings.
            if isinstance(settings, SettingsBaseModel) or not _is_another_kind(e):
                raise
            # Other models can have several kinds, e.g. the heat distribution. An update of another
            # kind replaces the former one. If the update is not valid, the setup refuses it.
            return update
    if isinstance(update, dict) and isinstance(settings, dict):
        merged = dict(settings)
        for key, value in update.items():
            merged[key] = _merge_settings(merged[key], value) if key in merged else value
        return merged
    return update


_Method = TypeVar("_Method", bound=Callable[..., Any])
# REST requests change the configuration in several threads. Reentrant: the changes nest.
_settings_lock = threading.RLock()


def _one_at_a_time(method: _Method) -> _Method:
    """Let only one thread at a time change or save the configuration."""

    @functools.wraps(method)
    def locked(*args: Any, **kwargs: Any) -> Any:
        with _settings_lock:
            return method(*args, **kwargs)

    return cast(_Method, locked)


@contextmanager
def configuration_change() -> Iterator[None]:
    """Change the configuration without another thread changing or saving it meanwhile.

    Lets a check of the current configuration and the change that depends on it run as one, e.g.
    a REST precondition. The lock is reentrant: the changes inside take it again.
    """
    with _settings_lock:
        yield


# What EOS and EOSdash write if the configuration file is missing.
MINIMUM_CONFIG_CONTENT = '{ "general": { "version": "' + __version__ + '" } }'


def _unused_backup_file(config_file: Path) -> Path:
    """Return the path for a backup of the configuration that does not exist yet.

    A restore and the migration of the configuration file can make one in the same second.

    Args:
        config_file (Path): The configuration file.
    """
    now = to_datetime()
    for seconds in range(60):
        backup_id = to_datetime(now.add(seconds=seconds), as_string="YYYYMMDDHHmmss")
        backup_file = config_file.with_suffix(f".{backup_id}")
        if not backup_file.exists():
            break
    return backup_file


def _file_data(content: Optional[bytes]) -> Any:
    """Return the data a configuration file holds, None if it can not be read."""
    try:
        return None if content is None else json.loads(content)
    except ValueError:
        return None


# Path of a setting, e.g. ("devices", "batteries")
SettingPath = tuple[str, ...]
_INVERTERS: SettingPath = ("devices", "inverters")
_IMPORT_LIMIT: SettingPath = ("devices", "grid_connection", "import_limit_w")

# Groups with the field of their members that has to match the key of the member
_ID_FIELDS: dict[SettingPath, str] = {
    **{("devices", group): "device_id" for group in DEVICE_MAP_GROUPS},
    ("thermal", "zones"): "zone_id",
}


def _non_finite_paths(value: Any, path: SettingPath = ()) -> Iterator[SettingPath]:
    """Yield the paths of all infinite numbers and NaN in a setting or a group of settings."""
    if isinstance(value, float) and not math.isfinite(value):
        yield path
    if isinstance(value, BaseModel):
        value = value.__dict__
    elif isinstance(value, (list, tuple)):
        value = {str(index): item for index, item in enumerate(value)}
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _non_finite_paths(item, (*path, str(key)))


def _refuse_non_finite(settings: dict[str, Any], previous: dict[str, Any]) -> None:
    """Refuse infinite numbers and NaN.

    JSON has no such numbers: the configuration could not be sent any more, and the
    configuration file would lose the setting. A setting that was not finite before, e.g. from the
    environment, does not block another change.

    Args:
        settings (dict[str, Any]): The changed sections.
        previous (dict[str, Any]): These sections before the change.

    Raises:
        ValueError: If a setting is not finite any more.
    """
    paths = set(_non_finite_paths(settings)) - set(_non_finite_paths(previous))
    if paths:
        names = ", ".join(sorted("/".join(path) for path in paths))
        raise ValueError(f"Not a finite number: {names}")


def _replaced_groups(value: Any, path: SettingPath) -> set[SettingPath]:
    """Return the paths of the groups that a value set at a path replaces as a whole.

    A group is a dictionary, e.g. ``devices/batteries``. A field of a model that was not sent is
    not replaced, it falls back to the lower settings sources.

    Args:
        value (Any): The value that was set. None clears a group.
        path (SettingPath): The path of the value.

    Returns:
        set[SettingPath]: The paths of the groups.
    """
    if value is None or isinstance(value, dict):
        return {path}
    groups: set[SettingPath] = set()
    if isinstance(value, SettingsBaseModel):
        for field in value.model_fields_set:
            if (member := getattr(value, field)) is not None:
                groups |= _replaced_groups(member, (*path, field))
    return groups


def _former_section(sources: list[dict[str, Any]]) -> str:
    """Return the former section of the optimizer that the settings sources name.

    Args:
        sources (list[dict[str, Any]]): Settings of the sources, highest priority first.
    """
    for settings in sources:
        optimization = settings.get("optimization")
        if isinstance(optimization, dict) and "algorithm" in optimization:
            return "genetic0" if optimization["algorithm"] == "GENETIC0" else "genetic"
    return "genetic"


def _with_former_planning(settings: dict[str, Any], section: str) -> dict[str, Any]:
    """Return the settings of a source with the planning fields of a former section moved."""
    optimization = settings.get("optimization")
    if isinstance(optimization, dict) and isinstance(former := optimization.get(section), dict):
        moved = former_planning_values(section, former)
        return {**settings, "optimization": {**moved, **optimization}}
    return settings


def _file_planning(file: dict[str, Any], higher: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the planning settings that only apply because of the configuration file.

    Former fields also imply values, e.g. GENETIC0 a measurement age, and which source counts
    is only known for the merged settings. So the sources are compared with and without the file.

    Args:
        file (dict[str, Any]): Settings of the configuration file.
        higher (list[dict[str, Any]]): Settings with priority over the file, highest first.
    """

    def merged(sources: list[dict[str, Any]], section: str) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for settings in reversed(sources):
            settings = _with_former_planning(settings, section)
            if isinstance(optimization := settings.get("optimization"), dict):
                result = _merge_settings(result, optimization)
        return result

    def effective(sources: list[dict[str, Any]]) -> dict[str, Any]:
        try:
            # The section can differ from the one of the last setup.
            return normalize_optimization_settings(merged(sources, _former_section(sources)))
        except (TypeError, ValueError) as ex:
            # Without the file another former section can count. The next setup checks it.
            logger.debug(f"Former planning settings can not be converted: {ex}")
            planning = merged(sources, section="")
            for section in ("genetic", "genetic0"):
                planning.pop(section, None)
            planning.setdefault("algorithm", "GENETIC")  # Not the defaults without a section
            return normalize_optimization_settings(planning)

    def added(values: dict[str, Any], others: dict[str, Any]) -> dict[str, Any]:
        result = {}
        for key, value in values.items():
            other = others.get(key)
            if isinstance(value, dict) and isinstance(other, dict):
                if member := added(value, other):
                    result[key] = member
            elif key not in others or value != other:
                result[key] = value
        return result

    return added(effective([*higher, file]), effective(higher))


def _without_overridden(settings: dict[str, Any], higher: dict[str, Any]) -> dict[str, Any]:
    """Return the settings of a source without those that another source overrides."""
    remaining = {}
    for key, value in settings.items():
        if key not in higher:
            remaining[key] = value
        elif isinstance(value, dict) and isinstance(higher[key], dict):
            if member := _without_overridden(value, higher[key]):
                remaining[key] = member
    return remaining


def _without_defaults(settings: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    """Return the settings without the values that are the same in the defaults."""
    remaining = {}
    for key, value in settings.items():
        if isinstance(value, dict) and isinstance(default := defaults.get(key), dict):
            remaining[key] = _without_defaults(value, default)
        elif key not in defaults or value != defaults[key]:
            remaining[key] = value
    return remaining


def _add_named_values(
    settings: dict[str, Any],
    model: BaseModel,
    named: dict[str, Any],
    path: SettingPath = (),
) -> set[SettingPath]:
    """Add the values of a model to settings where other settings name a value.

    Settings without default values do not override a source that holds another value. With the
    default values added they do.

    Args:
        settings (dict[str, Any]): The settings to add to, changed in place. Values they already
            hold are kept.
        model (BaseModel): The model that holds the values.
        named (dict[str, Any]): The settings that name the values to add.
        path (SettingPath): The path of the model.

    Returns:
        set[SettingPath]: The paths of the groups, e.g. of devices, that were named.
    """
    groups: set[SettingPath] = set()
    for key, other in named.items():
        field = type(model).model_fields.get(key)
        if field is None or field.exclude:
            continue
        value = getattr(model, key)
        if isinstance(value, SettingsBaseModel) and isinstance(other, dict):
            member = settings.setdefault(key, {})
            groups |= _add_named_values(member, value, other, (*path, key))
            if not member:
                del settings[key]
            continue
        if isinstance(value, dict) or (value is None and isinstance(other, dict)):
            groups.add((*path, key))
        dumped = model.model_dump(include={key}, exclude_computed_fields=True)
        settings.setdefault(key, dumped[key])
    return groups


def _without_groups(settings: Any, groups: set[SettingPath]) -> Any:
    """Return the settings of a source without the groups.

    A dictionary that gets empty is left out as well: to_config_json() would take it for a value
    of the source, and not save what was set at runtime instead.

    Args:
        settings (Any): The settings, not changed.
        groups (set[SettingPath]): The paths of the groups to leave out.

    Returns:
        Any: The settings without the groups. Models are kept as they are.
    """
    if not groups or not isinstance(settings, dict):
        return settings
    remaining = {}
    for key, value in settings.items():
        below = {path[1:] for path in groups if path[0] == key}
        if () in below:
            continue
        member = _without_groups(value, below)
        if member or not value:
            remaining[key] = member
    return remaining


def _holds_setting(data: dict[str, Any], migrated: "SettingsEOSDefaults") -> bool:
    """Return whether data holds a setting of EOS, besides the version.

    Args:
        data (dict[str, Any]): The data, e.g. of a configuration file.
        migrated (SettingsEOSDefaults): The settings migrated from the data.

    Returns:
        bool: True if the data names a setting of this version, or one of an older version that got
            another value than the default.
    """
    version: set[SettingPath] = {("general", "version")}
    named: dict[str, Any] = {}
    _add_named_values(named, migrated, data)
    if _without_groups(named, version):
        return True
    values, defaults = (
        _without_groups(model.model_dump(mode="json", exclude_computed_fields=True), version)
        for model in (migrated, SettingsEOSDefaults())
    )
    return values != defaults


def _without_unusable_data_folder(
    data: dict[str, Any], current: Path
) -> tuple[dict[str, Any], list[str]]:
    """Leave out the data folder of another system if it can not be created here.

    The start of EOS leaves it out of the configuration file, too. An absolute path of another
    platform, e.g. of Windows on Linux, is a relative one here. It would be created in the working
    directory, so it is left out unless it is in use already.

    Args:
        data (dict[str, Any]): The content of the configuration file, not changed.
        current (Path): The data folder in use.

    Returns:
        tuple[dict[str, Any], list[str]]: The content without the setting, and its path if it was
            left out.
    """
    general = data.get("general")
    folder = general.get("data_folder_path") if isinstance(general, dict) else None
    if not isinstance(general, dict) or not isinstance(folder, str):
        return data, []
    is_foreign = not Path(folder).is_absolute() and (
        PureWindowsPath(folder).is_absolute() or PurePosixPath(folder).is_absolute()
    )
    if not is_foreign or is_home_assistant_addon() or Path(folder) == current:
        with contextlib.suppress(ValueError):
            GeneralSettings(data_folder_path=Path(folder))
            return data, []
    general = {key: value for key, value in general.items() if key != "data_folder_path"}
    return {**data, "general": general}, ["general/data_folder_path"]


# The Home Assistant add-on can not change them
_ADD_ON_PORTS = ("server/port", "server/eosdash_port")
# Settings that are only valid if this system has the user or the file
_SYSTEM_SETTINGS = (
    "server/run_as_user",
    "elecfee/elecfeeimport/import_file_path",
    "elecprice/elecpriceimport/import_file_path",
    "feedintariff/feedintariffimport/import_file_path",
    "load/loadimport/import_file_path",
    "pvforecast/pvforecastimport/import_file_path",
    "weather/weatherimport/import_file_path",
)


def _is_unusable(path: str, value: Any) -> bool:
    """Return whether this system can not use the value of a setting that depends on it."""
    is_port = path in _ADD_ON_PORTS
    if is_port and not is_home_assistant_addon():
        return False  # An invalid port is an error on every system
    if not isinstance(value, int if is_port else str):
        return False
    for key in reversed(path.split("/")):
        value = {key: value}
    try:
        SettingsEOSDefaults.model_validate(value)
    except (OSError, ValueError):  # OSError: the folder of the file is not readable
        return True
    return False


def _without_unusable_settings(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Leave out what is only valid on another system: the user, import files and add-on ports.

    The start of EOS leaves them out of the configuration file, too.

    Args:
        data (dict[str, Any]): The content of the configuration file, not changed.

    Returns:
        tuple[dict[str, Any], list[str]]: The content without these settings, and their paths.
    """
    data = deepcopy(data)
    unusable = []
    for path in (*_ADD_ON_PORTS, *_SYSTEM_SETTINGS):
        # A file of an older version names the setting by another path
        for name in (path, *(old for old, new in MIGRATION_MAP.items() if new == path)):
            *groups, key = name.split("/")
            group: Any = data
            for part in groups:
                group = group.get(part) if isinstance(group, dict) else None
            if isinstance(group, dict) and _is_unusable(path, group.get(key)):
                del group[key]
                if path not in unusable:
                    unusable.append(path)
    return data, unusable


# The referring setting and what it needs, e.g. ("heat source 'hp'", "thermal zone 'living'")
Reference = tuple[str, str]


class RestoreResult(NamedTuple):
    """Result of `ConfigEOS.restore_settings`.

    Attributes:
        missing_secrets (list[str]): The paths of the masked secrets without a current value, e.g.
            ``"adapter/mqtt/password"``. They are not set. Not the example values of settings that
            the file does not use.
        unknown_settings (list[str]): The paths that are no settings of this version. They are left
            out. Not those within a device, see `unknown_settings`.
        unusable_settings (list[str]): The paths that this system can not use. They are left out:
            ``"general/data_folder_path"`` if the directory can not be created,
            ``"server/run_as_user"`` if the user does not exist, the ``import_file_path`` of a
            provider if the file does not exist, and other ports in the Home Assistant add-on.
        backup_id (Optional[str]): The ID of the backup of the configuration before, None if there
            is none.
        saved (bool): False if the configuration file does not get the restored configuration
            without an explicit save.
    """

    missing_secrets: list[str]
    unknown_settings: list[str]
    unusable_settings: list[str]
    backup_id: Optional[str]
    saved: bool


class ThermalReferenceError(ValueError):
    """The thermal settings, devices and channels do not fit together.

    Attributes:
        references (set[Reference]): All the references without a member.
    """

    def __init__(self, message: str, references: set[Reference]) -> None:
        """Initialize the error.

        Args:
            message (str): What is wrong.
            references (set[Reference]): All the references without a member.
        """
        super().__init__(message)
        self.references = references


def _missing_references(error: Optional[ValueError]) -> set[Reference]:
    """Return the references without a member that made a setup of the settings fail."""
    missing: set[Reference] = set()
    if isinstance(error, ValidationError):
        for detail in error.errors():
            cause = detail.get("ctx", {}).get("error")
            if isinstance(cause, ThermalReferenceError):
                missing |= cause.references
    return missing


def _has_import_limit(settings: Any) -> bool:
    """Return whether settings to apply hold an import limit of the grid connection."""
    for key in _IMPORT_LIMIT:
        settings = settings.get(key) if isinstance(settings, dict) else getattr(settings, key, None)
    return settings is not None


def _former_import_limit(sources: list[dict[str, Any]]) -> Optional[float]:
    """Return the lowest import limit of the grid connection, None if no inverter has one.

    Args:
        sources (list[dict[str, Any]]): The settings of all sources in priority sequence. Their
            inverters may have the former import limit, which limits the whole grid connection.

    Returns:
        Optional[float]: The limit the settings have with all inverters of the sources.
    """
    inverters: dict[str, Any] = {}
    grid: dict[str, Any] = {}
    for source in reversed(sources):
        devices = source.get("devices")
        if not isinstance(devices, dict):
            continue
        members = devices.get("inverters")
        for key, inverter in (members if isinstance(members, dict) else {}).items():
            if isinstance(inverter, dict) and FORMER_IMPORT_LIMIT in inverter:
                inverters[key] = {FORMER_IMPORT_LIMIT: inverter[FORMER_IMPORT_LIMIT]}
        connection = devices.get("grid_connection")
        if isinstance(connection, SettingsBaseModel):
            connection = connection.model_dump(exclude_unset=True)
        grid.update(connection or {})
    if not inverters:
        return None
    moved = move_former_import_limit({"inverters": inverters, "grid_connection": grid})
    return moved["grid_connection"].get("import_limit_w")


_MISSING = object()


def _keep_out_of_config_file(
    config: dict[str, Any],
    unsaved: dict[str, Any],
    built: Any,
    file: Any,
    init: Any,
    runtime: Any,
) -> None:
    """Replace the values of a settings source that is not saved by the config file values.

    ``unsaved`` holds the settings of a source whose values are not saved to the configuration
    file, e.g. the environment variables. Where the configuration to save still has the value
    it was built with, it gets the value of the configuration file, or none if the file has
    none. A section that no other settings source holds is left out as a whole, with the values
    derived from the source, e.g. the ID of a device. Values set at runtime or changed since the
    configuration was built are kept.

    Args:
        config (dict[str, Any]): The configuration to save, changed in place.
        unsaved (dict[str, Any]): The settings of the source at the same level.
        built (Any): The configuration to save as it was built, at the same level.
        file (Any): The settings of the configuration file at the same level.
        init (Any): The init settings at the same level.
        runtime (Any): The runtime settings at the same level.
    """

    def child(node: Any, key: str) -> Any:
        """Return the value of the key in node, _MISSING if there is none."""
        return node.get(key, _MISSING) if isinstance(node, dict) else _MISSING

    for key, value in unsaved.items():
        runtime_value = child(runtime, key)
        if runtime_value is not _MISSING and not (
            isinstance(value, dict) and isinstance(runtime_value, dict)
        ):
            continue  # Set at runtime
        config_value = config.get(key, _MISSING)
        built_value = child(built, key)
        file_value = child(file, key)
        init_value = child(init, key)
        unchanged = config_value == built_value
        held = not all(v is _MISSING for v in (file_value, init_value, runtime_value))
        if isinstance(value, dict) and value and (held or not unchanged):
            # Other values may be next to the ones of the source: only take out the latter.
            if config_value is _MISSING and built_value is not _MISSING:
                continue  # Removed since the configuration was built
            if config_value is _MISSING or isinstance(config_value, dict):
                node: dict[str, Any] = config_value if isinstance(config_value, dict) else {}
                _keep_out_of_config_file(
                    node, value, built_value, file_value, init_value, runtime_value
                )
                if node:
                    config[key] = node
                continue
        if not unchanged:
            continue  # Changed since the configuration was built
        if file_value is _MISSING:
            config.pop(key, None)
        else:
            config[key] = deepcopy(file_value)


class GeneralSettings(SettingsBaseModel):
    """General settings."""

    # Legacy configuration-path metadata populated by ConfigEOS._setup_config_file.
    _config_file_path: ClassVar[Path | None] = None
    _config_folder_path: ClassVar[Path | None] = None

    config_save_mode: ConfigSaveMode = Field(
        default=ConfigSaveMode.AUTOMATIC,
        json_schema_extra={
            "description": (
                "Configuration file save mode for configuration changes "
                "['MANUAL', 'AUTOMATIC']. Defaults to 'AUTOMATIC'."
            ),
        },
        examples=["AUTOMATIC", "MANUAL"],
    )

    config_save_interval_sec: int = Field(
        default=60,
        ge=5,
        json_schema_extra={
            "description": ("Automatic configuration file saving interval [seconds]."),
            "examples": [60],
        },
    )

    home_assistant_addon: bool = Field(
        default_factory=is_home_assistant_addon,
        json_schema_extra={"description": "EOS is running as home assistant add-on."},
        exclude=True,
    )

    version: Optional[str] = Field(
        default=None,  # keep None here, will be set elsewhere
        json_schema_extra={"description": "Configuration file version."},
        examples=["0.0.0"],
    )

    data_folder_path: Path = Field(
        default_factory=default_data_folder_path,
        json_schema_extra={
            "description": "Path to EOS data folder.",
        },
    )

    # Validate this raw default to Path. Retain the string so
    # exclude_defaults preserves the output path in migrated configurations.
    data_output_subpath: Optional[Path] = Field(
        default="output",
        validate_default=True,
        json_schema_extra={"description": "Sub-path for the EOS output data folder."},
    )

    latitude: Optional[float] = Field(
        default=52.52,
        ge=-90.0,
        le=90.0,
        json_schema_extra={
            "description": "Latitude in decimal degrees between -90 and 90. North is positive (ISO 19115) (°)"
        },
    )
    longitude: Optional[float] = Field(
        default=13.405,
        ge=-180.0,
        le=180.0,
        json_schema_extra={"description": "Longitude in decimal degrees within -180 to 180 (°)"},
    )

    timezone_override: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "description": (
                "IANA timezone name, e.g. 'Europe/Berlin'. If set, 'timezone' is this "
                "value instead of the timezone looked up from latitude and longitude, "
                "and the lookup data (~25 MB) is never loaded. Defaults to None (look up)."
            ),
            "examples": [None, "Europe/Berlin"],
        },
    )

    @field_validator("timezone_override", mode="after")
    @classmethod
    def validate_timezone_override(cls, value: Optional[str]) -> Optional[str]:
        """Ensure the timezone override is a known IANA timezone name."""
        if value is None:
            return None
        try:
            name = pendulum.timezone(value).name
        except Exception as e:
            raise ValueError(f"Unknown timezone '{value}'.") from e
        return _canonicalize_tz_name(name)

    # Computed fields
    @computed_field  # type: ignore[prop-decorator]
    @property
    def timezone(self) -> Optional[str]:
        """Timezone: 'timezone_override' if set, else looked up from latitude and longitude."""
        if self.timezone_override is not None:
            return self.timezone_override
        if self.latitude is not None and self.longitude is not None:
            return to_timezone(location=(self.latitude, self.longitude), as_string=True)
        return None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def data_output_path(self) -> Optional[Path]:
        """Computed data_output_path based on data_folder_path."""
        if self.home_assistant_addon:
            # Only /data is persistent for home assistant add-on
            return Path("/data/output")
        return get_absolute_path(self.data_folder_path, self.data_output_subpath)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def config_folder_path(self) -> Optional[Path]:
        """Path to EOS configuration directory."""
        return self.config._config_file_path.parent

    @computed_field  # type: ignore[prop-decorator]
    @property
    def config_file_path(self) -> Optional[Path]:
        """Path to EOS configuration file."""
        return self.config._config_file_path

    compatible_versions: ClassVar[list[str]] = [__version__]

    @field_validator("data_folder_path", mode="after")
    @classmethod
    def validate_data_folder_path(cls, value: Optional[Union[str, Path]]) -> Path:
        """Ensure dir is available."""
        if is_home_assistant_addon():
            # Force to home assistant add-on /data directory
            return Path("/data")
        if value is None:
            return default_data_folder_path()
        if isinstance(value, str):
            value = Path(value)
        try:
            value.resolve()
            value.mkdir(parents=True, exist_ok=True)
        except Exception:
            raise ValueError(f"Data folder path '{value}' is not a directory.")
        return value


# The general settings that ``GeneralSettings.timezone`` is derived from.
_ZONE_FIELDS = ("timezone_override", "latitude", "longitude")


class SettingsEOS(pydantic_settings.BaseSettings, PydanticModelNestedValueMixin):
    """Settings for all EOS.

    Only used to update the configuration with specific settings.
    """

    general: Optional[GeneralSettings] = Field(
        default=None, json_schema_extra={"description": "General Settings"}
    )
    cache: Optional[CacheCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Cache Settings"}
    )
    database: Optional[DatabaseCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Database Settings"}
    )
    ems: Optional[EnergyManagementCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Energy Management Settings"}
    )
    logging: Optional[LoggingCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Logging Settings"}
    )
    devices: Optional[DevicesCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Devices Settings"}
    )
    thermal: Optional[ThermalCommonSettings] = Field(
        default=None,
        json_schema_extra={
            "description": "Optional thermal planning settings; disabled by default."
        },
    )
    measurement: Optional[MeasurementCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Measurement Settings"}
    )
    optimization: Optional[OptimizationCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Optimization Settings"}
    )
    prediction: Optional[PredictionCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Prediction Settings"}
    )
    presence: Optional[PresenceCommonSettings] = Field(
        default=None,
        json_schema_extra={"description": "Optional learned presence prediction settings"},
    )
    elecfee: Optional[ElecFeeCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Electricity Fee Settings"}
    )
    elecprice: Optional[ElecPriceCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Electricity Price Settings"}
    )
    feedintariff: Optional[FeedInTariffCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Feed In Tariff Settings"}
    )
    load: Optional[LoadCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Load Settings"}
    )
    pvforecast: Optional[PVForecastCommonSettings] = Field(
        default=None, json_schema_extra={"description": "PV Forecast Settings"}
    )
    weather: Optional[WeatherCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Weather Settings"}
    )
    server: Optional[ServerCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Server Settings"}
    )
    utils: Optional[UtilsCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Utilities Settings"}
    )
    adapter: Optional[AdapterCommonSettings] = Field(
        default=None, json_schema_extra={"description": "Adapter Settings"}
    )
    eosdash: Optional[EOSdashCommonSettings] = Field(
        default=None, json_schema_extra={"description": "EOS-Dash Settings"}
    )

    model_config = pydantic_settings.SettingsConfigDict(
        env_nested_delimiter="__",
        nested_model_default_partial_update=True,
        env_prefix="EOS_",
        ignored_types=(classproperty,),
    )

    @field_validator("devices", mode="wrap")
    @classmethod
    def validate_devices_at_site(
        cls, value: Any, handler: ValidatorFunctionWrapHandler, info: ValidationInfo
    ) -> Any:
        """Read device times without timezone in the zone of the general settings given with them.

        A partial update may hold only some of the general settings or none. The ones it does
        not set are those of the configuration in use.
        """
        general = info.data.get("general")
        in_use = getattr(SettingsBaseModel.config, "general", None)
        if not issubclass(cls, SettingsEOSDefaults) and in_use is not None:
            given = {
                name: getattr(general, name)
                for name in _ZONE_FIELDS
                if general is not None and name in general.model_fields_set
            }
            general = in_use.model_copy(update=given)
        with validating_with(general):
            if issubclass(cls, SettingsEOSDefaults):
                return handler(value)
            with validating_partial_update():
                return handler(value)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: Type[pydantic_settings.BaseSettings],
        init_settings: pydantic_settings.PydanticBaseSettingsSource,
        env_settings: pydantic_settings.PydanticBaseSettingsSource,
        dotenv_settings: pydantic_settings.PydanticBaseSettingsSource,
        file_secret_settings: pydantic_settings.PydanticBaseSettingsSource,
    ) -> tuple[pydantic_settings.PydanticBaseSettingsSource, ...]:
        """Take the settings only from the given values.

        Settings given to EOS, e.g. by ``PUT /v1/config`` or by a configuration migration, hold
        exactly the given values. The environment is a settings source of ``ConfigEOS`` only, so
        its values do not become runtime settings or part of a migrated configuration file.
        """
        return (init_settings,)


class SettingsEOSDefaults(SettingsEOS):
    """Settings for all of EOS with defaults.

    Used by ConfigEOS instance to make all fields available.
    """

    general: GeneralSettings = Field(default_factory=GeneralSettings)
    cache: CacheCommonSettings = Field(default_factory=CacheCommonSettings)
    database: DatabaseCommonSettings = Field(default_factory=DatabaseCommonSettings)
    ems: EnergyManagementCommonSettings = Field(default_factory=EnergyManagementCommonSettings)
    logging: LoggingCommonSettings = Field(default_factory=LoggingCommonSettings)
    devices: DevicesCommonSettings = Field(default_factory=DevicesCommonSettings)
    thermal: ThermalCommonSettings = Field(default_factory=ThermalCommonSettings)
    measurement: MeasurementCommonSettings = Field(default_factory=MeasurementCommonSettings)
    optimization: OptimizationCommonSettings = Field(default_factory=OptimizationCommonSettings)
    prediction: PredictionCommonSettings = Field(default_factory=PredictionCommonSettings)
    presence: PresenceCommonSettings = Field(default_factory=PresenceCommonSettings)
    elecfee: ElecFeeCommonSettings = Field(default_factory=ElecFeeCommonSettings)
    elecprice: ElecPriceCommonSettings = Field(default_factory=ElecPriceCommonSettings)
    feedintariff: FeedInTariffCommonSettings = Field(default_factory=FeedInTariffCommonSettings)
    load: LoadCommonSettings = Field(default_factory=LoadCommonSettings)
    pvforecast: PVForecastCommonSettings = Field(default_factory=PVForecastCommonSettings)
    weather: WeatherCommonSettings = Field(default_factory=WeatherCommonSettings)
    server: ServerCommonSettings = Field(default_factory=ServerCommonSettings)
    utils: UtilsCommonSettings = Field(default_factory=UtilsCommonSettings)
    adapter: AdapterCommonSettings = Field(default_factory=AdapterCommonSettings)
    eosdash: EOSdashCommonSettings = Field(default_factory=EOSdashCommonSettings)

    @model_validator(mode="after")
    def validate_thermal_references(self) -> "SettingsEOSDefaults":
        """Validate staged heat-source bindings without collecting or scheduling data."""
        missing = self._missing_thermal_references()
        heat_sources = self.devices.heat_sources
        known_zones = set(self.thermal.zones)
        existing_ids = {
            device_id
            for collection in (
                self.devices.batteries,
                self.devices.electric_vehicles,
                self.devices.inverters,
                self.devices.home_appliances,
            )
            for device_id in (collection or {})
        }
        if existing_ids.intersection(heat_sources):
            raise ThermalReferenceError(
                "Heat-source device IDs must be unique across device groups", missing
            )
        planned_zones: dict[str, str] = {}
        for device in heat_sources.values():
            unknown = set(device.zone_ids) - known_zones
            if unknown:
                raise ThermalReferenceError(
                    f"Heat source {device.device_id!r} references unknown thermal zones: "
                    f"{sorted(unknown)}",
                    missing,
                )
            if device.enabled and device.kind == "heat_pump":  # one planned source per zone
                for zone_id in device.zone_ids:
                    first = planned_zones.setdefault(zone_id, device.device_id)
                    if first != device.device_id:
                        raise ThermalReferenceError(
                            f"Thermal zone {zone_id!r} is heated by two heat sources, "
                            f"{first!r} and {device.device_id!r}",
                            missing,
                        )
        for zone in self.thermal.zones.values():
            if (
                zone.presence_area_id is not None
                and zone.presence_area_id not in self.presence.zones
            ):
                raise ThermalReferenceError(
                    f"Thermal zone {zone.zone_id!r} references an unknown presence area", missing
                )
        if self.presence.provider is not None:
            for binding in self.presence.zones.values():
                channel = self.measurement.channels.get(binding.measurement_key)
                if channel is None or channel.quantity != "presence":
                    raise ThermalReferenceError(
                        "Presence providers require a typed EOS presence measurement channel",
                        missing,
                    )
        return self

    def _missing_thermal_references(self) -> set[Reference]:
        """Return all references of the thermal settings to members that do not exist."""
        missing = {
            (f"heat source {device.device_id!r}", f"thermal zone {zone_id!r}")
            for device in self.devices.heat_sources.values()
            for zone_id in device.zone_ids
            if zone_id not in self.thermal.zones
        }
        for zone in self.thermal.zones.values():
            area = zone.presence_area_id
            if area is not None and area not in self.presence.zones:
                missing.add((f"thermal zone {zone.zone_id!r}", f"presence area {area!r}"))
        if self.presence.provider is not None:
            for key, binding in self.presence.zones.items():
                channel = self.measurement.channels.get(binding.measurement_key)
                if channel is None or channel.quantity != "presence":
                    missing.add((f"presence zone {key!r}", f"channel {binding.measurement_key!r}"))
        return missing

    def __hash__(self) -> int:
        # Just for usage in configmigrate, finally overwritten when used by ConfigEOS.
        # This is mutable, so pydantic does not set a hash.
        return id(self)

    def validate_optimization_horizons(self) -> "SettingsEOSDefaults":
        """Report a forecast budget that cannot serve the optimization horizons.

        This never rejects a configuration. ``prediction.hours`` is a general
        setting that also serves callers with nothing to do with optimization,
        and refusing it here would stop EOS from starting over a horizon the
        user may not even optimize on. A tail that does not fit is simply
        shortened, and a control horizon that does not fit is caught by the
        optimizer itself, which knows exactly which forecast series ran out.
        """
        control = self.optimization.horizon_hours
        tail = self.optimization.tail_horizon_hours
        prediction = self.prediction.hours
        if prediction is None or prediction < control:
            logger.warning(
                "Prediction horizon {} h is shorter than the {} h control horizon. Optimization "
                "runs will fail until prediction.hours covers the control horizon.",
                prediction,
                control,
            )
        elif prediction < control + tail:
            logger.info(
                "Prediction horizon {} h covers the {} h control horizon but not the requested "
                "{} h tail. The tail is shortened to {} h; raise prediction.hours to use it fully.",
                prediction,
                control,
                tail,
                prediction - control,
            )
        return self


class ConfigEOS(SingletonMixin, SettingsEOSDefaults):
    """Singleton configuration handler for the EOS application.

    ConfigEOS extends `SettingsEOS` with support for  default configuration paths and automatic
    initialization.

    `ConfigEOS` ensures that only one instance of the class is created throughout the application,
    allowing consistent access to EOS configuration settings. This singleton instance loads
    configuration data from a predefined set of directories or creates a default configuration if
    none is found.

    Initialization Process:
      - Upon instantiation, the singleton instance attempts to load a configuration file in this order:
        1. The directory specified by the `EOS_CONFIG_DIR` environment variable
        2. The directory specified by the `EOS_DIR` environment variable.
        3. A platform specific default directory for EOS.
        4. The current working directory.
      - The first available configuration file found in these directories is loaded.
      - If no configuration file is found, a default configuration file is created in the platform
        specific default directory, and default settings are loaded into it.

    Attributes from the loaded configuration are accessible directly as instance attributes of
    `ConfigEOS`, providing a centralized, shared configuration object for EOS.

    Singleton Behavior:
      - This class uses the `SingletonMixin` to ensure that all requests for `ConfigEOS` return
        the same instance, which contains the most up-to-date configuration. Modifying the configuration
        in one part of the application reflects across all references to this class.

    Raises:
        FileNotFoundError: If no configuration file is found, and creating a default configuration fails.

    Example:
        To initialize and access configuration attributes (only one instance is created):
        .. code-block:: python

            config_eos = ConfigEOS()  # Always returns the same instance
                print(config_eos.prediction.hours)  # Access a setting from the loaded configuration

    """

    APP_NAME: ClassVar[str] = "net.akkudoktor.eos"  # reverse order
    APP_AUTHOR: ClassVar[str] = "akkudoktor"
    EOS_DIR: ClassVar[str] = "EOS_DIR"
    EOS_DATA_DIR: ClassVar[str] = "EOS_DATA_DIR"
    EOS_CONFIG_DIR: ClassVar[str] = "EOS_CONFIG_DIR"
    ENCODING: ClassVar[str] = "UTF-8"
    CONFIG_FILE_NAME: ClassVar[str] = "EOS.config.json"
    _init_config_eos: ClassVar[dict[str, bool]] = {
        "with_init_settings": True,
        "with_env_settings": True,
        "with_dotenv_settings": True,
        "with_file_settings": True,
        "with_file_secret_settings": True,
    }
    _config_file_path: ClassVar[Optional[Path]] = None
    # Why the configuration file could not be loaded, None if it was loaded. The automatic save
    # never replaces such a file by the default configuration EOS falls back to.
    _config_file_load_error: ClassVar[Optional[str]] = None
    # The settings of the configuration file are in use, from a load that succeeded. If the
    # file then becomes unreadable, the error is raised instead of falling back to the
    # defaults, see lazy_file_settings(). _file_settings_loaded is the same for the setup
    # that is running; _setup() takes it over only if the setup succeeds.
    _config_file_in_use: ClassVar[bool] = False
    _file_settings_loaded: ClassVar[bool] = False
    # Whether settings are only tried, see _settings_error().
    _is_trial: ClassVar[bool] = False
    # Why the settings of the configuration file are left out, see _build_settings().
    _rejected_file_error: ClassVar[Optional[str]] = None
    # Whether a failed migration of the configuration file is an error, see _build_settings().
    _require_valid_file: ClassVar[bool] = False
    # Why EOS must not plan, see planning_block().
    _planning_block: ClassVar[Optional[str]] = None
    # Content of the configuration file as EOS last read or saved it, None if its settings are not
    # in use. The automatic save does not replace a file with another content.
    _config_file_content: ClassVar[Optional[bytes]] = None
    _config_autosave: ClassVar[str] = ""
    # The configuration the automatic save last left out, and the edited file it kept instead.
    _config_not_saved: ClassVar[Optional[tuple[str, bytes]]] = None
    # Settings provided at runtime, e.g. by the REST interface. Highest priority after CLI.
    _runtime_settings: ClassVar[dict[str, Any]] = {}
    # Paths of the groups, e.g. of devices, that were replaced at runtime. The runtime settings
    # hold them as a whole, the sources below must not add members to them. Also the path of the
    # import limit, if it replaces the former one of the inverters.
    _runtime_groups: ClassVar[set[SettingPath]] = set()
    # Counts the setups and nested value changes, see `settings_generation()`.
    _settings_generation: ClassVar[int] = 0
    # Settings of the settings sources by the last setup, by source name (see
    # settings_customise_sources()), and the settings data built from them (see _setup()).
    _source_settings: ClassVar[dict[str, dict[str, Any]]] = {}
    _built_settings_data: ClassVar[Any] = None
    # Sources whose values are not saved to the configuration file, see to_config_json().
    _unsaved_sources: ClassVar[tuple[str, ...]] = ("cli", "env", "dotenv", "secrets")
    # A ClassVar: without the annotation pydantic makes it a private attribute,
    # and the class attribute would be a (truthy) descriptor object.
    _force_documentation_mode: ClassVar[bool] = False
    # Device profile problems logged last, see _log_device_profile_problems().
    _device_profile_problems: ClassVar[tuple[tuple[str, ...], tuple[str, ...]]] = ((), ())
    # Adaptive PV database warning logged last, see log_adaptive_pv_database_warning().
    # None until the EOS server has set up its logging, and always in other processes.
    _adaptive_pv_database_warning: ClassVar[Optional[tuple[str, ...]]] = None

    def __hash__(self) -> int:
        # ConfigEOS is a singleton
        return hash("config_eos")

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, ConfigEOS):
            return False
        # ConfigEOS is a singleton
        return True

    @classmethod
    # Pydantic Settings accepts zero-argument callables as well as source objects.
    def settings_customise_sources(  # type: ignore[override]
        cls,
        settings_cls: Type[pydantic_settings.BaseSettings],
        init_settings: pydantic_settings.PydanticBaseSettingsSource,
        env_settings: pydantic_settings.PydanticBaseSettingsSource,
        dotenv_settings: pydantic_settings.PydanticBaseSettingsSource,
        file_secret_settings: pydantic_settings.PydanticBaseSettingsSource,
    ) -> tuple[pydantic_settings.PydanticBaseSettingsSource | Callable[[], dict[str, Any]], ...]:
        """Customizes the order and handling of settings sources for a pydantic_settings.BaseSettings subclass.

        This method determines the sources for application configuration settings, including
        environment variables, dotenv files and JSON configuration files.
        It ensures that a default configuration file exists and creates one if necessary.

        Args:
            settings_cls (Type[pydantic_settings.BaseSettings]): The Pydantic BaseSettings class for
                which sources are customized.
            init_settings (pydantic_settings.PydanticBaseSettingsSource): The initial settings source, typically passed at runtime.
            env_settings (pydantic_settings.PydanticBaseSettingsSource): Settings sourced from environment variables.
            dotenv_settings (pydantic_settings.PydanticBaseSettingsSource): Settings sourced from a dotenv file.
            file_secret_settings (pydantic_settings.PydanticBaseSettingsSource): Unused (needed for parent class interface).

        Returns:
            tuple[pydantic_settings.PydanticBaseSettingsSource, ...]: A tuple of settings sources in the order they     should be applied.

        Behavior:
            1. Checks for the existence of a JSON configuration file in the expected location.
            2. If the configuration file does not exist, creates the directory (if needed) and
               attempts to create a default configuration file in the location. If the creation
               fails, a temporary configuration directory is used.
            3. Creates a `pydantic_settings.JsonConfigSettingsSource` for the configuration
               file.
            4. Updates class attributes `GeneralSettings._config_folder_path` and
               `GeneralSettings._config_file_path` to reflect the determined paths.
            5. Returns a tuple containing all provided and newly created settings sources in
               the desired order.

        Notes:
            - This method logs an error if the default configuration file in the normal
              configuration directory cannot be created.
            - It ensures that a fallback to a default configuration file is always possible.
        """

        def lazy_config_cli_settings() -> dict:
            """CLI settings.

            This function runs at **instance creation**, not class definition. Ensures if ConfigEOS
            is recreated this function is run.
            """
            args, args_unknown = cli_argument_parser().parse_known_args()  # defaults to sys.ARGV

            # Initialize nested settings dictionary
            settings: dict[str, Any] = {}

            # Helper function to set nested dictionary values
            def set_nested(dict_obj: dict[str, Any], path: str, value: Any) -> None:
                """Set a value in a nested dictionary using dot notation path."""
                parts = path.split(".")
                current = dict_obj
                for part in parts[:-1]:
                    if part not in current:
                        current[part] = {}
                    current = current[part]
                current[parts[-1]] = value

            # Only the name of the started module counts, its directory may be called anything
            is_eosdash = Path(sys.argv[0]).stem == "eosdash"

            # Server host
            if args.host is not None:
                if is_eosdash:
                    # Config is read from EOSdash
                    set_nested(settings, "server.eosdash_host", args.host)
                    logger.debug(f"CLI arg: server.eosdash_host set to {args.host}")
                else:
                    set_nested(settings, "server.host", args.host)
                    logger.debug(f"CLI arg: server.host set to {args.host}")

            # Server port
            if args.port is not None:
                if is_eosdash:
                    # Config is read from EOSdash
                    set_nested(settings, "server.eosdash_port", args.port)
                    logger.debug(f"CLI arg: server.eosdash_port set to {args.port}")
                else:
                    set_nested(settings, "server.port", args.port)
                    logger.debug(f"CLI arg: server.port set to {args.port}")

            # Server startup_eosdash
            if args.startup_eosdash is not None:
                set_nested(settings, "server.startup_eosdash", args.startup_eosdash)
                logger.debug(f"CLI arg: server.startup_eosdash set to {args.startup_eosdash}")

            # Logging level (skip if "none" as that means don't change)
            if args.log_level is not None and args.log_level.lower() != "none":
                log_level = args.log_level.upper()
                if log_level in LOGGING_LEVELS:
                    set_nested(settings, "logging.console_level", log_level)
                    logger.debug(f"CLI arg: logging.console_level set to {log_level}")
                else:
                    logger.warning(f"Invalid log level '{args.log_level}' ignored")

            if args.run_as_user is not None:
                set_nested(settings, "server.run_as_user", args.run_as_user)
                logger.debug(f"CLI arg: server.run_as_user set to {args.run_as_user}")

            if args.reload is not None:
                set_nested(settings, "server.reload", args.reload)
                logger.debug(f"CLI arg: server.reload set to {args.reload}")

            return settings

        def lazy_runtime_settings() -> dict:
            """Runtime settings.

            Settings provided during runtime, e.g. by the REST interface. They supersede any
            setting from the environment or the configuration file until they are reset.
            """
            return deepcopy(cls._runtime_settings)

        def lazy_config_file_settings() -> dict:
            """Config file settings.

            Resolves/ creates config file path.

            This function runs at **instance creation**, not class definition. Ensures if ConfigEOS
            is recreated this function is run.
            """
            config_file_path, exists = cls._get_config_file_path()
            if not exists:
                # Create minimum config file
                if config_file_path.is_relative_to(ConfigEOS.package_root_path):
                    # Never write into package directory
                    error_msg = (
                        f"Could not create minimum config file. "
                        f"Config file path '{config_file_path}' is within package root "
                        f"'{ConfigEOS.package_root_path}'"
                    )
                    logger.error(error_msg)
                    raise RuntimeError(error_msg)
                try:
                    config_file_path.parent.mkdir(parents=True, exist_ok=True)
                    config_file_path.write_text(MINIMUM_CONFIG_CONTENT, encoding="utf-8")
                except Exception as exc:
                    # Create minimum config in temporary config directory as last resort
                    error_msg = (
                        f"Could not create minimum config file in {config_file_path.parent}: {exc}"
                    )
                    logger.error(error_msg)
                    temp_dir = Path(tempfile.mkdtemp())
                    info_msg = f"Using temporary config directory {temp_dir}"
                    logger.info(info_msg)
                    config_file_path = temp_dir / config_file_path.name
                    config_file_path.write_text(MINIMUM_CONFIG_CONTENT, encoding="utf-8")

            # Remember for other lazy settings and computed_field
            cls._config_file_path = config_file_path

            return {}

        def lazy_data_folder_path_settings() -> dict:
            """Data folder path settings.

            This function runs at **instance creation**, not class definition. Ensures if ConfigEOS
            is recreated this function is run.
            """
            # Updates path to the data directory.
            settings = {
                "general": {
                    "data_folder_path": default_data_folder_path(),
                },
            }

            return settings

        def lazy_init_settings() -> dict:
            """Init settings.

            This function runs at **instance creation**, not class definition. Ensures if ConfigEOS
            is recreated this function is run.
            """
            if not cls._init_config_eos.get("with_init_settings", True):
                logger.debug("Config initialisation with init settings is disabled.")
                return {}

            settings = init_settings()

            return settings

        def lazy_env_settings() -> dict:
            """Env settings.

            This function runs at **instance creation**, not class definition. Ensures if ConfigEOS
            is recreated this function is run.
            """
            if not cls._init_config_eos.get("with_env_settings", True):
                logger.debug("Config initialisation with env settings is disabled.")
                return {}

            settings = env_settings()

            return settings

        def lazy_dotenv_settings() -> dict:
            """Dotenv settings.

            This function runs at **instance creation**, not class definition. Ensures if ConfigEOS
            is recreated this function is run.
            """
            if not cls._init_config_eos.get("with_dotenv_settings", True):
                logger.debug("Config initialisation with dotenv settings is disabled.")
                return {}

            settings = dotenv_settings()

            return settings

        def lazy_file_settings() -> dict:
            """File settings.

            This function runs at **instance creation**, not class definition. Ensures if ConfigEOS
            is recreated this function is run.

            Ensures the config file exists and creates a backup if necessary.
            """
            cls._config_file_content = None
            cls._config_file_load_error = None
            cls._file_settings_loaded = False
            if not cls._init_config_eos.get("with_file_settings", True):
                cls._planning_block = None
                logger.debug("Config initialisation with file settings is disabled.")
                return {}

            config_file = cls._config_file_path  # provided by lazy_config_file_settings
            if config_file is None:
                # This should not happen
                raise RuntimeError("Config file path not set.")

            settings = {}
            try:
                if cls._rejected_file_error is not None:
                    cls._planning_block = (
                        "The configuration file holds an invalid value, see the log. EOS does "
                        "not plan and keeps the file. Correct the file and restart EOS."
                    )
                    raise ValueError(cls._rejected_file_error)
                # They may name another site, which the device times in the file refer to.
                overrides = [lazy_env_settings(), lazy_dotenv_settings()]
                backup_file = _unused_backup_file(config_file)
                if migrate_config_file(config_file, backup_file, overrides):
                    # Read before the settings: an edit in between is then not taken as loaded.
                    cls._config_file_content = config_file.read_bytes()
                    # If the config file does have the correct version add it as settings source
                    settings = pydantic_settings.JsonConfigSettingsSource(
                        settings_cls, json_file=config_file
                    )()
                    cls._file_settings_loaded = True
                    cls._planning_block = None  # Not before: the file may be unreadable now
                else:
                    cls._config_file_load_error = "the file could not be read or migrated"
                    config_data = json.loads(config_file.read_text(encoding="utf-8"))
                    # The file can be read, so the migration failed.
                    cls._planning_block = (
                        "The configuration file could not be migrated, see the log. EOS does "
                        "not plan and keeps the file. Correct the file and restart EOS."
                    )
                    settings = migrate_file_data(config_data, overrides)
                    cls._file_settings_loaded = True
                    cls._planning_block = None  # Only the migrated file could not be written
            except Exception as ex:
                if cls._require_valid_file and isinstance(ex, MigrationError):
                    raise
                cls._config_file_load_error = str(ex)
            if (
                cls._config_file_load_error is not None
                and not settings
                and not cls._file_settings_loaded
                and cls._config_file_in_use
                and cls._rejected_file_error is None
            ):
                if cls._is_trial:
                    return deepcopy(cls._source_settings.get("file", {}))  # Of the last setup
                # The settings in use came from this file. Falling back to the defaults
                # would silently drop them, so raise like for an invalid value and let
                # _setup() keep the running configuration. At the start, and while EOS
                # already runs without the file, the fallback below stays.
                raise ValueError(
                    f"Configuration file '{config_file}' could not be loaded: "
                    f"{cls._config_file_load_error.rstrip('.')}. The running configuration is kept. "
                    "Correct the file and reload it (POST /v1/config/reset or restart EOS)."
                )
            if cls._config_file_load_error is not None:
                fallback = "its migrated settings" if settings else "default config"
                logger.error(
                    f"Error reading config file '{config_file}' (falling back to {fallback}): "
                    f"{cls._config_file_load_error}. The configuration is not saved automatically "
                    "until the file is loaded, so the file is kept. Fix the file and reload it "
                    "(POST /v1/config/reset or restart EOS), or save the current configuration "
                    "explicitly (PUT /v1/config/file), which keeps a copy of the file."
                )

            return settings

        def lazy_file_secret_settings() -> dict:
            """File secret settings.

            This function runs at **instance creation**, not class definition. Ensures if ConfigEOS
            is recreated this function is run.
            """
            if not cls._init_config_eos.get("with_file_secret_settings", True):
                logger.debug("Config initialisation with file secret settings is disabled.")
                return {}

            settings = file_secret_settings()

            return settings

        @functools.cache
        def loaded_settings() -> list[dict]:
            """Settings of all sources. Each source is loaded once, in priority sequence."""
            return [source() for source in sources]

        @functools.cache
        def former_section() -> str:
            """Former section of the optimizer that the source with the highest priority names."""
            return _former_section(loaded_settings())

        def loaded(position: int) -> Callable[[], dict]:
            """Return the settings of the source at a position of `sources`.

            Each source on its own, also the runtime settings: its former planning fields take
            precedence over lower sources like the new ones.
            """

            @functools.wraps(sources[position])
            def loaded_source() -> dict:
                return _with_former_planning(loaded_settings()[position], former_section())

            return loaded_source

        def remembered(name: str, source: Callable[[], dict]) -> Callable[[], dict]:
            """Remember the settings of a source as cls._source_settings[name]."""

            @functools.wraps(source)
            def remembered_source() -> dict:
                """Settings of the source, remembered for to_config_json()."""
                # Each source on its own: its former fields take precedence like the new ones.
                settings = convert_former_source(source())
                cls._source_settings[name] = deepcopy(settings)
                if isinstance(devices := settings.get("devices"), dict):
                    # Where the import limit applies, so it is not saved by to_config_json()
                    try:
                        devices = move_former_import_limit(devices)
                    except ValueError as ex:
                        # Another source may override it. The combined settings are checked.
                        logger.debug(f"Former import limit of the source '{name}': {ex}")
                    cls._source_settings[name]["devices"] = deepcopy(devices)
                if name == "cli":  # The only one above the runtime settings
                    return settings
                cls._source_settings[name] = _without_groups(
                    cls._source_settings[name], cls._runtime_groups
                )
                return _without_groups(settings, cls._runtime_groups)

            return remembered_source

        def with_former_import_limit(source: Callable[[], dict]) -> Callable[[], dict]:
            """Add the import limit of inverters that were replaced at runtime to a source."""

            @functools.wraps(source)
            def limited_source() -> dict:
                settings = source()
                if _INVERTERS not in cls._runtime_groups or _IMPORT_LIMIT in cls._runtime_groups:
                    return settings  # The inverters still have it, or it was replaced
                limit = _former_import_limit(loaded_settings())
                if limit is None:
                    return settings
                grid = {"grid_connection": {"import_limit_w": limit}}
                return _merge_settings(settings, {"devices": grid})

            return limited_source

        # All the settings sources in priority sequence
        # The settings are all lazyly evaluated at instance creation time to allow for
        # runtime configuration.
        sources: list[Callable[[], dict]] = [
            lazy_config_cli_settings,  # Prio high
            lazy_runtime_settings,  # settings provided during runtime
            lazy_env_settings,
            lazy_dotenv_settings,
            lazy_config_file_settings,  # resolves/creates config file path
            lazy_file_settings,  # actually loads JSON config values
            lazy_init_settings,
            lazy_data_folder_path_settings,
            lazy_file_secret_settings,  # Prio low
        ]
        names = ("cli", None, "env", "dotenv", None, "file", "init", None, "secrets")

        return tuple(
            with_former_import_limit(loaded(position))
            if sources[position] is lazy_runtime_settings
            else loaded(position)
            if name is None
            else remembered(name, loaded(position))
            for position, name in enumerate(names)
        )

    @classproperty
    def package_root_path(cls) -> Path:
        """Compute the package root path."""
        return Path(__file__).parent.parent.resolve()

    @classmethod
    def documentation_mode(cls) -> bool:
        """Are we running in documentation mode.

        Some checks may be relaxed to allow for proper documentation execution,
        and runtime state is left out of the documentation.

        Documentation mode is set explicitly: by the documentation generators
        (``_force_documentation_mode``) or by the Sphinx configuration
        (``sys._called_from_sphinx``). Merely having Sphinx imported, e.g. by a
        test in the same process, does not enable it.
        """
        is_sphinx = getattr(sys, "_called_from_sphinx", False)
        return bool(cls._force_documentation_mode or is_sphinx)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initializes the singleton ConfigEOS instance.

        Configuration data is loaded from a configuration file or a default one is created if none
        exists.
        """
        # Check for singleton guard
        if hasattr(self, "_initialized"):
            logger.debug("Config init called again with parameters {} {}", args, kwargs)
            return
        logger.debug("Config init with parameters {} {}", args, kwargs)
        # Do not pass self - the first positional argument of pydantic_settings.BaseSettings
        # is _case_sensitive, which would make environment variable lookup case sensitive.
        self._setup(*args, **kwargs)

    @_one_at_a_time
    def _setup(
        self,
        *args: Any,
        require_valid_file: bool = False,
        changed_sections: Iterable[str] = (),
        **kwargs: Any,
    ) -> None:
        """Re-initialize global settings.

        Args:
            *args (Any): Passed to the settings.
            require_valid_file (bool): See `_build_settings`.
            changed_sections (Iterable[str]): The sections where no number may become infinite or
                NaN.
            **kwargs (Any): Passed to the settings.
        """
        logger.debug("Config setup with parameters {} {}", args, kwargs)
        ConfigEOS._settings_generation += 1

        # Assure settings base knows the singleton EOS configuration
        SettingsBaseModel.config = self

        # (Re-)load settings - call base class init
        planning_block = ConfigEOS._planning_block
        file_content = ConfigEOS._config_file_content
        load_error = ConfigEOS._config_file_load_error
        # A new instance is a start of EOS: no file settings are in use yet, so an
        # unreadable file falls back to the defaults instead of raising.
        file_in_use = ConfigEOS._config_file_in_use if hasattr(self, "_initialized") else False
        ConfigEOS._config_file_in_use = file_in_use
        source_settings = ConfigEOS._source_settings
        tracked_values = self._tracked_values()
        # Pydantic fills this instance before the validators of the whole configuration run.
        previous_state = {
            name: copy(getattr(self, name))
            for name in ("__dict__", "__pydantic_fields_set__", "__pydantic_private__")
            if hasattr(self, "_initialized")
        }
        ConfigEOS._source_settings = dict(source_settings)
        previous = {section: self.__dict__.get(section) for section in changed_sections}
        try:
            self._build_settings(*args, require_valid_file=require_valid_file, **kwargs)
            _refuse_non_finite(
                {section: self.__dict__.get(section) for section in previous}, previous
            )
        except Exception:
            # The previous settings stay in use, and so does what saving them depends on.
            for name, value in previous_state.items():
                object.__setattr__(self, name, value)
            ConfigEOS._planning_block = planning_block
            ConfigEOS._config_file_content = file_content
            ConfigEOS._config_file_load_error = load_error or ConfigEOS._config_file_load_error
            ConfigEOS._config_file_in_use = file_in_use
            ConfigEOS._source_settings = source_settings
            raise
        ConfigEOS._config_file_in_use = ConfigEOS._file_settings_loaded
        ConfigEOS._config_not_saved = None
        # Lets to_config_json() tell which values changed after the setup
        ConfigEOS._built_settings_data = self._settings_data()
        if ConfigEOS._config_file_content != file_content:
            ConfigEOS._config_autosave = ""  # The file does not hold the last save any more

        self._initialized = True
        # Lazy: rendering the configuration evaluates all computed fields, e.g.
        # the battery profile lookups. Only do it if trace logging is enabled.
        logger.opt(lazy=True).trace("Config setup:\n{config}", config=self._settings_for_log)
        self._log_device_profile_problems()
        for path, value in self._tracked_values().items():
            if path in tracked_values and value != tracked_values[path]:
                try:
                    self._report_tracked_value(
                        path, tracked_values[path], self.get_nested_value(path)
                    )
                except Exception:
                    # The settings are valid and in use. An error raised here would make the
                    # caller take back the runtime settings only.
                    logger.exception(f"The change of '{path}' did not take full effect.")
        self.log_adaptive_pv_database_warning()

    def _tracked_values(self) -> dict[str, Any]:
        """Return the current values somebody tracks as plain data, see `track_nested_value`."""
        if not hasattr(self, "_initialized"):
            return {}
        return {
            path: to_jsonable_python(self.get_nested_value(path)) for path in self._tracked_paths()
        }

    def _build_settings(self, *args: Any, require_valid_file: bool = False, **kwargs: Any) -> None:
        """Build the settings from all sources.

        At the start of EOS, a configuration file with an invalid value is treated like a file that
        cannot be read: EOS reports the error and runs without the settings of the file. It does not
        plan, as the limits of the devices are missing. Changes at runtime stay possible until the
        file is corrected. Once a file is in use, its settings are better than none, so the error
        is raised.

        Args:
            *args (Any): Passed to the settings.
            require_valid_file (bool): Always raise the error, as the file is to be loaded.
            **kwargs (Any): Passed to the settings.

        Raises:
            ValidationError: If the settings are not valid.
            MigrationError: If `require_valid_file` is set and the file can not be migrated.
        """
        fall_back = not require_valid_file and (
            not hasattr(self, "_initialized")
            or (
                ConfigEOS._config_file_load_error is not None
                and not ConfigEOS._source_settings.get("file")
                and not ConfigEOS._config_file_in_use  # E.g. saved since the last setup
            )
        )
        ConfigEOS._require_valid_file = require_valid_file
        try:
            SettingsEOSDefaults.__init__(self, *args, **kwargs)
        except ValidationError as error:
            if not fall_back or ConfigEOS._config_file_load_error is not None:
                raise  # The settings of the file are not the reason, they are not in use
            # Without the values: one may be a credential.
            ConfigEOS._rejected_file_error = "; ".join(
                f"{'.'.join(map(str, detail['loc']))}: {detail['msg']}"
                for detail in error.errors(include_input=False, include_context=False)
            )
            try:
                SettingsEOSDefaults.__init__(self, *args, **kwargs)
            except ValidationError:
                raise error
            finally:
                ConfigEOS._rejected_file_error = None
        finally:
            ConfigEOS._require_valid_file = False

    def _settings_for_log(self) -> str:
        """Return the settings as JSON, without the values of credentials."""
        from akkudoktoreos.server.rest.secrets import redact

        return json.dumps(redact(self.model_dump(mode="json")), indent=2, default=str)

    def _log_device_profile_problems(self) -> None:
        """Log devices that cannot be resolved from their device profile.

        Battery and inverter profiles are checked once the configuration is set up, because
        the user profile directory depends on ``general.data_folder_path``.
        Problems are logged when they change, not on every settings update.
        """
        if self.documentation_mode():
            return
        try:
            errors, warnings = self.devices.check_device_profiles()
        except Exception:
            logger.exception("Device profile check failed.")
            return
        problems = (tuple(errors), tuple(warnings))
        if problems == ConfigEOS._device_profile_problems:
            return
        ConfigEOS._device_profile_problems = problems
        for message in errors:
            logger.error(message)
        for message in warnings:
            logger.warning(message)

    def log_adaptive_pv_database_warning(self, *, force: bool = False) -> None:
        """Warn when adaptive PV learning runs without a persistent database.

        Logged when the warning state changes, not on every settings update. The EOS server
        reports it first, with ``force``, once its configured logger is ready at the start.
        Before that, and in other processes such as EOSdash, nothing is logged.
        """
        if self.documentation_mode():
            return
        if not force and ConfigEOS._adaptive_pv_database_warning is None:
            return
        warnings = tuple(
            hint_pv(
                {
                    "pvforecast": {"provider": self.pvforecast.provider},
                    "database": {"provider": self.database.provider},
                }
            )
        )
        if not force and warnings == ConfigEOS._adaptive_pv_database_warning:
            return
        ConfigEOS._adaptive_pv_database_warning = warnings
        for message in warnings:
            logger.warning(message)

    @classmethod
    def settings_generation(cls) -> int:
        """Number that changes whenever the settings may have changed.

        It counts every setup of the settings (merge, reset, revert, update) and every
        `set_nested_value()`. Use it to keep values derived from the settings until the
        next change. A direct attribute assignment, e.g. ``config.general.latitude = 1.0``,
        does not count.

        Returns:
            The current generation.
        """
        return cls._settings_generation

    def merge_settings(self, settings: SettingsEOS) -> None:
        """Merges the provided settings into the global settings for EOS, with optional overwrite.

        Args:
            settings (SettingsEOS): The settings to apply globally.

        Raises:
            ValueError: If the `settings` is not a `SettingsEOS` instance.
        """
        if not isinstance(settings, SettingsEOS):
            error_msg = f"Settings must be an instance of SettingsEOS: '{settings}'."
            logger.error(error_msg)
            raise ValueError(error_msg)

        # Exclude None, unset and computed fields from generating settings.
        # Pydantic may use even provided computed field values instead of recalculating.
        self.merge_settings_from_dict(
            settings.model_dump(exclude_none=True, exclude_unset=True, exclude_computed_fields=True)
        )

    @_one_at_a_time
    def merge_settings_from_dict(self, data: dict) -> None:
        """Merges the provided dictionary data into the runtime settings.

        The data is added to the runtime settings, which have priority over the environment and
        the EOS configuration file. All configuration sources are re-evaluated afterwards.

        Args:
            data (dict): Dictionary containing field values to merge into the
                current settings instance.

        Raises:
            ValidationError: If the data contains invalid values for the defined fields.
            ValueError: If a number in the changed sections is not finite any more.

        Example:
            .. code-block:: python

                config = get_config()
                new_data = {"prediction": {"hours": 24}, "server": {"port": 8000}}
                config.merge_settings_from_dict(new_data)

        """
        if isinstance(devices := data.get("devices"), dict):
            devices = convert_client_devices(
                devices,
                self.devices,
                former_version=is_former_version(data),
                direct_marketing=uses_direct_marketing(data, self.feedintariff),
            )
            data = {**data, "devices": devices}
        previous_settings = ConfigEOS._runtime_settings
        previous_groups = ConfigEOS._runtime_groups
        ConfigEOS._runtime_settings = _merge_settings(previous_settings, deepcopy(data))
        if _INVERTERS in previous_groups and _has_import_limit(data):
            ConfigEOS._runtime_groups = previous_groups | {_IMPORT_LIMIT}
        try:
            self._setup(changed_sections=data)
        except Exception:
            # Keep the runtime settings in sync with the actual configuration
            ConfigEOS._runtime_settings = previous_settings
            ConfigEOS._runtime_groups = previous_groups
            raise

    def get_nested_value(self, path: str) -> Any:
        """Read a current setting or the effective value at a supported former path."""
        path = planning_setting_path(path.strip("/"))
        if path == "optimization/algorithm":
            return "OHMRAKEL42"
        if path == "optimization/algorithms":
            return ["OHMRAKEL42"]
        if path == "optimization/genetic":
            return {field: getattr(self.optimization, field) for field in FORMER_PLANNING_FIELDS}
        if path == "optimization/genetic0":
            return {"penalties": self.optimization.penalties}
        keys = path.split("/")
        if len(keys) == 4 and keys[0] == "devices":
            _, group, device_id, field = keys
            if field in FORMER_FIELDS.get(group, {}) or (
                group == "inverters" and field == FORMER_IMPORT_LIMIT
            ):
                device = super().get_nested_value(f"devices/{group}/{device_id}")
                if field == FORMER_IMPORT_LIMIT:
                    return self.devices.grid_connection.import_limit_w
                adjustment_field, _ = FORMER_FIELDS[group][field]
                configured = getattr(device.profile_adjustment, adjustment_field)
                if configured is not None:
                    return configured
                if group == "inverters":
                    return getattr(device.resolve_operating_parameters(), field)
                key = "nominal_capacity_wh" if field == "capacity_wh" else field
                return getattr(device, f"effective_{key}")
        return super().get_nested_value(path)

    @_one_at_a_time
    def add_to_nested_list(self, path: str, items: list[Any]) -> bool:
        """Append the items a configured list does not hold yet, as one change.

        Reading and writing the list hold the configuration lock together, so a change of the
        list by another thread meanwhile is kept. Unlike set_nested_value(), the list is not
        remembered as runtime setting: a later change of the list in a configuration source,
        e.g. the configuration file, still takes effect. The caller adds the items again if
        it still needs them.

        Args:
            path (str): A '/'-separated path to a list setting, e.g. "measurement/load_emr_keys".
                A setting of ``None`` counts as an empty list.
            items (list[Any]): The items the list has to hold.

        Returns:
            bool: True if items were added, False if the list held them already.

        Raises:
            ValueError: If the extended list is not valid; the configuration is not changed,
                but counts as changed, like after set_nested_value().
        """
        current = list(self.get_nested_value(path) or [])
        missing = [item for item in items if item not in current]
        if not missing:
            return False
        self._apply_nested_value(path, [*current, *missing])
        return True

    def _identify_new_member(self, path: str) -> None:
        """Give a device or thermal zone that was added by setting one of its values its ID.

        A vehicle added this way has not passed the check of its group, so it gets the vehicle
        defaults here.

        Args:
            path (str): A '/'-separated path to the value that was set.

        Raises:
            ValueError: If the member is not valid.
        """
        keys = path.strip("/").split("/")
        id_field = _ID_FIELDS.get(tuple(keys[:2]))
        if id_field is None or len(keys) < 4:
            return
        group = super().get_nested_value("/".join(keys[:2]))
        member = group[keys[2]]
        if id_field not in member.model_fields_set:
            setattr(member, id_field, keys[2])
        if keys[1] == "electric_vehicles":
            group[keys[2]] = member.as_vehicle()

    def _check_parents(self, path: str) -> None:
        """Check the settings above a value that was set, e.g. the battery of a time window.

        Setting a value only checks the settings that directly hold it. The checks run on copies.
        References between sections are not checked, as the settings they need may follow.

        Args:
            path (str): A '/'-separated path to the value.

        Raises:
            ValueError: If settings are not valid with the value.
        """
        parents: list[tuple[BaseModel, str]] = []
        node: Any = self
        for key in path.strip("/").split("/")[:-1]:
            if isinstance(node, BaseModel):
                parents.append((node, key))
                node = getattr(node, key)
            else:
                node = node[int(key) if isinstance(node, list) else key]
            # Missing groups and items of a list were created without validation.
            if any(_is_incomplete(item) for item in (node if isinstance(node, list) else [node])):
                raise ValueError(_INCOMPLETE_SETTINGS)
        if not isinstance(node, BaseModel):
            parents = parents[:-1]  # The value is in a list or dictionary of the last one
        for parent, field in reversed(parents[1:]):
            try:
                # The validators of the value run again, too, and can change it.
                parent.__pydantic_validator__.validate_assignment(
                    parent.model_copy(), field, deepcopy(getattr(parent, field))
                )
            except ValidationError as e:
                raise ValueError(f"Error updating model: {e}") from e
            except AttributeError as e:
                # A new item of a list without its other required values, e.g. a household input
                raise ValueError(_INCOMPLETE_SETTINGS) from e

    def _apply_nested_value(self, path: str, value: Any) -> tuple[str, Any]:
        """Set a nested value in the model and count it as a settings change.

        The common part of set_nested_value() and add_to_nested_list(), without remembering
        the value as runtime setting. The caller holds the configuration lock.

        Args:
            path (str): A '/'-separated path to the nested attribute.
            value (Any): The new value.

        Returns:
            tuple[str, Any]: The changed section and a copy of it before the change, to restore
            it if a later step fails.

        Raises:
            ValueError: If the value is not valid; its section is restored.
        """
        keys = path.strip("/").split("/")
        section = keys[0]
        previous = deepcopy(self.__dict__.get(section))
        try:
            super().set_nested_value(path, value)
            _refuse_non_finite({section: self.__dict__.get(section)}, {section: previous})
            self._identify_new_member(path)
            self._check_parents(path)
            if keys[:2] == ["devices", "heat_sources"] and keys[3:4] == ["zone_ids"]:
                source_id = keys[2]
                source = self.devices.heat_sources[source_id]
                old_source = (
                    previous.heat_sources.get(source_id)
                    if isinstance(previous, DevicesCommonSettings)
                    else None
                )
                old_zone_ids = old_source.zone_ids if old_source is not None else []
                # Staged sources can already refer to a zone that will be added later.
                unknown = set(source.zone_ids).difference(self.thermal.zones, old_zone_ids)
                if unknown:
                    raise ValueError(
                        f"Heat source {source_id!r} references unknown thermal zones: "
                        f"{sorted(unknown)}"
                    )
        except Exception:
            # A check of several fields refuses a value that is already set. Restore only its
            # section: some settings are in none of the sources, e.g. those of adapters.
            if section in self.__dict__:
                self.__dict__[section] = previous
            raise
        finally:
            # Also after a partly applied change.
            ConfigEOS._settings_generation += 1
        return section, previous

    @_one_at_a_time
    def set_nested_value(self, path: str, value: Any) -> None:
        """Set a nested configuration value and remember it as runtime setting.

        Args:
            path (str): A '/'-separated path to the nested attribute (e.g. "server/port").
                It may be one of 0.4.0rc3 for a device or the GENETIC planning. The settings of
                the former search are checked, but change nothing.
            value (Any): The new value to set. A group, e.g. of devices, is replaced.

        Raises:
            ValueError: If the value is not valid, or other settings need a member of the group
                that the new value does not hold.
        """
        keys = path.strip("/").split("/")
        if keys[0] == "optimization" and "/".join(keys[1:]) in FORMER_SEARCH_SETTINGS:
            ignore_former_search_setting("/".join(keys[1:]), value)
            return
        if len(keys) == 2 and keys[0] == "optimization" and keys[1] in ("genetic", "genetic0"):
            if not isinstance(value, dict):
                raise ValueError("Expected an object for the former planning settings.")
            section = keys[1]
            planning = client_optimization_settings({"algorithm": section.upper(), section: value})
            if planning:
                self.merge_settings_from_dict({"optimization": planning})
            return
        if keys == ["optimization"]:
            value = client_optimization_settings(value)
        path = planning_setting_path(path)
        path, value, import_limit_w = convert_client_value(
            path, value, self.devices, uses_direct_marketing({}, self.feedintariff)
        )
        section, previous = self._apply_nested_value(path, value)
        runtime = (ConfigEOS._runtime_settings, ConfigEOS._runtime_groups)
        if import_limit_w is not None:
            self.set_nested_value("devices/grid_connection/import_limit_w", import_limit_w)

        # Remember as runtime setting to survive re-evaluation of the configuration sources.
        # List indices can not be expressed by the settings dictionary - remember the whole list.
        keys = []
        for key in path.strip("/").split("/"):
            # An index can have another form, too, e.g. -1 for the last item.
            if key.isdigit() or (
                keys and isinstance(super().get_nested_value("/".join(keys)), list)
            ):
                break
            keys.append(key)
        # A member of a group that was set as a whole is a model, see _merge_settings(). Below it,
        # remember the whole member: deep_merge() would replace it by the new value alone.
        known: Any = ConfigEOS._runtime_settings
        for position, key in enumerate(keys[:-1], start=1):
            known = known.get(key) if isinstance(known, dict) else None
            if isinstance(known, BaseModel):
                keys = keys[:position]
                break
        setting = self.get_nested_value("/".join(keys))
        if isinstance(setting, SettingsBaseModel) and not isinstance(known, SettingsBaseModel):
            setting = setting.model_dump(
                exclude_none=True, exclude_unset=True, exclude_computed_fields=True
            )
        elif isinstance(setting, list):
            setting = [
                item.model_dump(exclude_none=True, exclude_unset=True, exclude_computed_fields=True)
                if isinstance(item, SettingsBaseModel)
                else item
                for item in setting
            ]
        runtime_setting: dict[str, Any] = {}
        node = runtime_setting
        for key in keys[:-1]:
            node = node.setdefault(key, {})
        node[keys[-1]] = setting
        groups = _replaced_groups(super().get_nested_value(path), tuple(path.strip("/").split("/")))
        groups.discard(_IMPORT_LIMIT)  # None does not replace the limit of an inverter
        if _INVERTERS in ConfigEOS._runtime_groups | groups and _has_import_limit(runtime_setting):
            groups.add(_IMPORT_LIMIT)  # Set with or after the inverters: replaces their former one
        try:
            # A copy: the settings in use can be changed by a value that is refused afterwards.
            self._remember(deepcopy(runtime_setting), groups)
        except Exception:
            self.__dict__[section] = previous
            ConfigEOS._runtime_settings, ConfigEOS._runtime_groups = runtime
            raise

        if keys and keys[0] in ("devices", "general"):
            # Device settings and the data folder (user profiles) affect the batteries.
            self._log_device_profile_problems()
        if keys and keys[0] in ("pvforecast", "database"):
            self.log_adaptive_pv_database_warning()

    @classmethod
    def _remember(cls, setting: dict[str, Any], groups: set[SettingPath]) -> None:
        """Remember a value that was set as runtime setting.

        Args:
            setting (dict[str, Any]): The value, as settings.
            groups (set[SettingPath]): The paths of the groups it replaces.

        Raises:
            ValueError: If other settings need a member that a replaced group does not hold any
                more, e.g. a heat source its thermal zone. Every later setup would fail.
        """
        merged = deep_merge(ConfigEOS._runtime_settings, setting)
        if not groups:
            ConfigEOS._runtime_settings = merged
            return
        # The former members make the difference between both configurations.
        replaced = deep_merge(_without_groups(ConfigEOS._runtime_settings, groups), setting)
        all_groups = ConfigEOS._runtime_groups | groups
        before = cls._settings_error(merged, ConfigEOS._runtime_groups)
        after = cls._settings_error(replaced, all_groups)
        if after is not None and (
            before is None or _missing_references(after) - _missing_references(before)
        ):
            raise after  # Otherwise not valid with the former members either: others may follow
        ConfigEOS._runtime_settings = replaced
        ConfigEOS._runtime_groups = all_groups

    @classmethod
    def _settings_error(
        cls, runtime: dict[str, Any], groups: set[SettingPath]
    ) -> Optional[ValueError]:
        """Return why a setup with other runtime settings would fail, None if it would not.

        Args:
            runtime (dict[str, Any]): The runtime settings to try.
            groups (set[SettingPath]): The paths of the groups replaced at runtime.

        Returns:
            Optional[ValueError]: The error of the setup.
        """
        names = (
            "_runtime_settings",
            "_runtime_groups",
            "_source_settings",
            "_planning_block",
            "_config_file_content",
            "_config_file_load_error",
            "_config_file_in_use",
            "_file_settings_loaded",
            "_is_trial",
            "_config_file_path",
        )
        state = {name: getattr(ConfigEOS, name) for name in names}
        ConfigEOS._runtime_settings = runtime
        ConfigEOS._runtime_groups = groups
        ConfigEOS._source_settings = dict(ConfigEOS._source_settings)
        # If the file is unreadable now, try with its settings in use: they need the members too.
        ConfigEOS._is_trial = True
        try:
            SettingsEOSDefaults.__init__(object.__new__(cls))  # Not the singleton
        except ValueError as ex:
            return ex
        finally:
            for name, value in state.items():
                setattr(ConfigEOS, name, value)
        return None

    def reset_settings(self) -> None:
        """Reset all changed settings to environment/config file defaults.

        This functions basically deletes the settings provided before.

        Raises:
            ValueError: If the environment/config file holds an invalid value, also if a config file
                of an older version can not be migrated because of it. The settings stay as they
                are.
        """
        self._replace_runtime_settings({}, require_valid_file=True)

    @_one_at_a_time
    def _replace_runtime_settings(
        self,
        settings: dict[str, Any],
        groups: Optional[set[SettingPath]] = None,
        require_valid_file: bool = False,
        changed_sections: Iterable[str] = (),
    ) -> None:
        """Replace the settings provided before. If the setup fails, they stay in use.

        Args:
            settings (dict[str, Any]): The new runtime settings.
            groups (Optional[set[SettingPath]]): The paths of the groups they replace as a whole.
            require_valid_file (bool): See `_build_settings`.
            changed_sections (Iterable[str]): See `_setup`.
        """
        previous_settings = ConfigEOS._runtime_settings
        previous_groups = ConfigEOS._runtime_groups
        ConfigEOS._runtime_settings = settings
        ConfigEOS._runtime_groups = groups or set()
        try:
            self._setup(require_valid_file=require_valid_file, changed_sections=changed_sections)
        except Exception:
            ConfigEOS._runtime_settings = previous_settings
            ConfigEOS._runtime_groups = previous_groups
            raise

    @_one_at_a_time
    def revert_settings(self, backup_id: str) -> None:
        """Revert application settings to a stored backup.

        This method restores configuration values from a backup file identified
        by `backup_id`. The backup is expected to exist alongside the main
        configuration file, using the main config file's path but with the given
        suffix. Any settings previously applied will be overwritten. Values the backup does not
        hold get their default if the configuration file holds another one, and devices the
        backup does not hold are removed. Values that only come from the environment stay.

        Args:
            backup_id (str): The suffix used to locate the backup configuration
                file. Example: ``".bak"`` or ``".backup"``.

        Returns:
            None: The method does not return a value.

        Raises:
            FileNotFoundError: If the backup file cannot be found at the constructed path.
            json.JSONDecodeError: If the backup file exists but contains invalid JSON.
            TypeError: If the unpacked backup data fails to match the signature
                required by ``self._setup()``.
            OSError: If reading the backup file fails due to I/O issues.
            ValueError: If the backup holds an invalid value. The settings stay as they are.
        """
        config_file_path = self.general.config_file_path
        # Configuration setup initializes this path; should never raise.
        if config_file_path is None:
            raise AssertionError("Configuration file path is not initialized")
        backup_file_path = config_file_path.with_suffix(f".{backup_id}")
        if not backup_file_path.exists():
            error_msg = f"Configuration backup `{backup_id}` not found."
            logger.error(error_msg)
            raise FileNotFoundError(error_msg)

        with backup_file_path.open("r", encoding="utf-8") as f:
            backup_data: dict[str, Any] = json.load(f)
        self._replace_file_settings(
            *self._settings_to_restore(backup_data, config_file_path, allow_defaults=True)
        )

    @_one_at_a_time
    def restore_settings(self, data: dict[str, Any]) -> RestoreResult:
        """Replace the settings by the ones of a configuration file, e.g. of another system.

        Works like `revert_settings`. A masked secret keeps its current value. The configuration
        before is kept as a backup.

        The configuration is saved at once, unless the save mode is manual. A configuration file that
        could not be loaded is always replaced, and a copy of it is kept: the automatic save never
        replaces such a file, and it can keep EOS from planning.

        Args:
            data (dict[str, Any]): The content of the configuration file, not changed.

        Returns:
            RestoreResult: What the restore left out, the backup, and whether it is saved.

        Raises:
            ValueError: If the data holds no setting of EOS or an invalid value. The settings stay
                as they are.
        """
        try:
            json.dumps(data, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            # Such a text could neither be saved nor returned after the restore.
            raise ValueError("The data holds a text that is not valid Unicode.") from None
        # Imported here: the package of the REST server imports the configuration.
        from akkudoktoreos.server.rest.secrets import restore_masked, strip_masked

        config_file_path = self.general.config_file_path
        if config_file_path is None:
            raise ValueError("Configuration file path unknown.")
        unsaved = [ConfigEOS._source_settings.get(name, {}) for name in ConfigEOS._unsaved_sources]
        data, unusable = _without_unusable_data_folder(data, self.general.data_folder_path)
        data, unusable_here = _without_unusable_settings(data)
        unusable += unusable_here
        # The migration also accepts a path as a key, so only its result names all addresses.
        addresses = settings_file_data(migrate_config_data(strip_masked(data), reject_invalid=True))
        settings, missing = restore_masked(
            data, self._settings_data(), unsaved, addresses=addresses
        )
        missing = [path for path in missing if not is_unused_example(data, path.replace("/", "."))]
        restored, groups = self._settings_to_restore(settings, config_file_path)
        unknown = unknown_settings(settings)  # Before the setup migrates the configuration file
        load_error = ConfigEOS._config_file_load_error
        backup_file = self._back_up_settings(config_file_path)
        try:
            self._replace_file_settings(restored, groups)
        except Exception:
            if backup_file is not None:
                backup_file.unlink(missing_ok=True)
            raise
        # The setup has loaded the file again: it may be broken only since then.
        load_error = load_error or ConfigEOS._config_file_load_error
        return RestoreResult(
            missing_secrets=missing,
            unknown_settings=unknown,
            unusable_settings=unusable,
            backup_id=None if backup_file is None else backup_file.suffix[1:],
            saved=(
                load_error is not None or self.general.config_save_mode == ConfigSaveMode.AUTOMATIC
            )
            and self._save_restored(load_error),
        )

    def _save_restored(self, load_error: Optional[str]) -> bool:
        """Save the restored configuration, also in place of a file that could not be loaded.

        Args:
            load_error (Optional[str]): Why the file could not be loaded, None if it was loaded.

        Returns:
            bool: False if the file can not be written. EOS then stays as it was with the file.
        """
        planning_block = ConfigEOS._planning_block
        ConfigEOS._planning_block = None  # No setting is taken from the file any more
        # The setup may have loaded the file now, if the new settings override what was invalid.
        ConfigEOS._config_file_load_error = load_error
        try:
            self.to_config_file()
        except (OSError, ValueError) as e:
            ConfigEOS._planning_block = planning_block
            logger.error(f"Could not save the restored configuration: {e}")
            return False
        return True

    def _back_up_settings(self, config_file_path: Path) -> Optional[Path]:
        """Save the current configuration as a backup for `revert_settings`.

        Args:
            config_file_path (Path): The configuration file in use.

        Returns:
            Optional[Path]: The backup. None if it can not be written, or if EOS runs without the
                settings of the configuration file, as it could not be loaded: the settings are not
                the ones of the user then, and `to_config_file` keeps a copy of the file.
        """
        if ConfigEOS._config_file_load_error is not None and not ConfigEOS._config_file_in_use:
            logger.warning("No backup of the configuration: its file could not be loaded.")
            return None
        backup_file = _unused_backup_file(config_file_path)
        try:
            backup_file.touch(mode=0o600)  # It holds the secrets, like the configuration file
            backup_file.write_text(self.to_config_json(), encoding="utf-8", newline="\n")
            if config_file_path.exists():
                shutil.copymode(config_file_path, backup_file)
        except OSError as e:
            backup_file.unlink(missing_ok=True)
            logger.warning(f"Could not back up the configuration to '{backup_file}': {e}")
            return None
        logger.info(f"Backed up the configuration to '{backup_file}'.")
        return backup_file

    def _settings_to_restore(
        self, backup_data: dict[str, Any], config_file_path: Path, allow_defaults: bool = False
    ) -> tuple[dict[str, Any], set[SettingPath]]:
        """Return the runtime settings that replace the current ones by a backup.

        Args:
            backup_data (dict[str, Any]): The content of the backup.
            config_file_path (Path): The configuration file in use.
            allow_defaults (bool): Accept data without any setting, as the backup of a
                configuration that has only default values.

        Returns:
            tuple[dict[str, Any], set[SettingPath]]: The settings, and the paths of the groups they
                replace as a whole.

        Raises:
            ValueError: If the backup holds an invalid value, or no setting.
        """
        backup_settings = migrate_config_data(backup_data, reject_invalid=True)

        # Backup settings are runtime settings - they supersede environment and config file. So
        # do the defaults the backup names, and those of values only the config file holds.
        # A validator can change a default value, e.g. to a path, so exclude_defaults keeps it. It
        # must not override the environment either.
        settings, defaults = (
            model.model_dump(exclude_none=True, exclude_defaults=True, exclude_computed_fields=True)
            for model in (backup_settings, SettingsEOSDefaults())
        )
        settings = _without_defaults(settings, defaults)
        _add_named_values(settings, backup_settings, backup_data)
        if not allow_defaults and not _holds_setting(backup_data, backup_settings):
            # The migration left out all keys, only the defaults would remain.
            raise ValueError("The data is not an EOS configuration: it holds no setting of EOS.")
        file_settings = self._current_file_settings(config_file_path)
        higher = [ConfigEOS._source_settings.get(name, {}) for name in ("env", "dotenv")]
        effective = file_settings
        for source in higher:
            effective = _without_overridden(effective, source)
        if "optimization" in file_settings:
            effective["optimization"] = _file_planning(file_settings, higher)
        groups = _add_named_values(settings, backup_settings, effective)
        if _INVERTERS in groups and _has_import_limit(settings):
            groups.add(_IMPORT_LIMIT)  # Not the one of the inverters of the config file
        return settings, groups

    def _replace_file_settings(self, settings: dict[str, Any], groups: set[SettingPath]) -> None:
        """Replace the runtime settings by ones that also replace those of the configuration file.

        An unreadable configuration file does not stop it.

        Args:
            settings (dict[str, Any]): The settings, see `_settings_to_restore`.
            groups (set[SettingPath]): The paths of the groups they replace as a whole.

        Raises:
            ValueError: If a value is invalid. The settings stay as they are.
        """
        file_in_use = ConfigEOS._config_file_in_use
        ConfigEOS._config_file_in_use = False
        try:
            self._replace_runtime_settings(settings, groups, changed_sections=settings)
        except Exception:
            ConfigEOS._config_file_in_use = file_in_use
            raise

    @staticmethod
    def _current_file_settings(config_file: Path) -> dict[str, Any]:
        """Return what a setup loads from the configuration file as it is now.

        The file can have been saved or edited since the last setup. Like in a setup, only a file
        of another version is migrated: the migration adds fields that the file does not name.

        Args:
            config_file (Path): The configuration file.

        Returns:
            dict[str, Any]: The settings, empty if the setup falls back to the defaults.
        """
        if not ConfigEOS._init_config_eos.get("with_file_settings", True):
            return {}
        try:
            settings = json.loads(config_file.read_text(encoding="utf-8"))
            higher = [ConfigEOS._source_settings.get(name, {}) for name in ("env", "dotenv")]
            match settings:
                case {"general": {"version": version}} if version == __version__:
                    pass
                case _:
                    settings = migrate_file_data(settings, higher)
            section = _former_section([*higher, settings])
            return convert_former_source(_with_former_planning(settings, section))
        except Exception as ex:
            logger.debug(f"No settings of the configuration file '{config_file}': {ex}")
            return {}

    def list_backups(self) -> dict[str, dict[str, Any]]:
        """List available configuration backup files and extract metadata.

        Backup files are identified by sharing the same stem as the main config
        file but having a different suffix. Each backup file is assumed to contain
        a JSON object.

        The returned dictionary uses `backup_id` (suffix) as keys. The value for
        each key is a dictionary including:
        - ``storage_time``: The file modification timestamp in ISO-8601 format.
        - ``version``: Version information found in the backup file (defaults to ``"unknown"``).

        Returns:
            dict[str, dict[str, Any]]: Mapping of backup identifiers to metadata.

        Raises:
            OSError: If directory scanning or file reading fails.
            json.JSONDecodeError: If a backup file cannot be parsed as JSON.
        """
        result: dict[str, dict[str, Any]] = {}

        base_path = self.general.config_file_path
        # Configuration setup initializes this path; should never raise.
        if base_path is None:
            raise AssertionError("Configuration file path is not initialized")
        parent = base_path.parent
        stem = base_path.stem

        # Iterate files next to config file
        for file in parent.iterdir():
            if file.is_file() and file.stem == stem and file != base_path:
                backup_id = file.suffix[1:]

                # Read version from file
                with file.open("r", encoding="utf-8") as f:
                    data: dict[str, Any] = json.load(f)

                # Extract version safely
                version = data.get("general", {}).get("version", "unknown")

                # Read file modification time (OS-independent)
                ts = file.stat().st_mtime
                storage_time = to_datetime(ts, as_string=True)
                result[backup_id] = {
                    "date_time": storage_time,
                    "version": version,
                }

        return result

    @classmethod
    def _get_config_file_path(cls) -> tuple[Path, bool]:
        """Find a valid configuration file or return the desired path for a new config file.

        Searches:
            1. environment variable directory
            2. user configuration directory
            3. current working directory

        If there is no configuration file yet, the directory given by EOS_CONFIG_DIR is used for
        the new one, even if it does not exist. The caller has to create it.

        If running as Home Assistat add-on returns /data/config/EOS.config.json.

        Returns:
            tuple[Path, bool]: The path to the configuration file and if there is already a config file there
        """
        if is_home_assistant_addon():
            # Only /data is persistent for home assistant add-on
            cfile = Path("/data/config") / cls.CONFIG_FILE_NAME
            logger.debug(f"Config file forced to: '{cfile}'")
            return cfile, cfile.exists()

        config_dirs = []
        # Directory explicitly set by EOS_CONFIG_DIR that has yet to be created
        missing_config_dir: Optional[Path] = None

        # 1. Directory specified by EOS_CONFIG_DIR
        config_dir: Optional[Union[Path, str]] = os.getenv(cls.EOS_CONFIG_DIR)
        if config_dir:
            logger.debug(f"Environment EOS_CONFIG_DIR: '{config_dir}'")
            is_absolute = Path(config_dir).is_absolute()
            config_dir = Path(config_dir).resolve()
            if config_dir.exists():
                config_dirs.append(config_dir)
            else:
                logger.info(f"Environment EOS_CONFIG_DIR: '{config_dir}' does not exist.")
                if is_absolute:
                    missing_config_dir = config_dir

        # 2. Directory specified by EOS_DIR / EOS_CONFIG_DIR
        eos_dir = os.getenv(cls.EOS_DIR)
        eos_config_dir = os.getenv(cls.EOS_CONFIG_DIR)
        if eos_dir and eos_config_dir:
            logger.debug(f"Environment EOS_DIR/EOS_CONFIG_DIR: '{eos_dir}/{eos_config_dir}'")
            config_dir = get_absolute_path(eos_dir, eos_config_dir)
            if config_dir:
                config_dir = Path(config_dir).resolve()
                if config_dir.exists():
                    config_dirs.append(config_dir)
                else:
                    logger.info(
                        f"Environment EOS_DIR/EOS_CONFIG_DIR: '{config_dir}' does not exist."
                    )
            else:
                logger.debug(
                    f"Environment EOS_DIR/EOS_CONFIG_DIR: '{eos_dir}/{eos_config_dir}' not a valid path"
                )

        # 3. Directory specified by EOS_DIR
        config_dir = os.getenv(cls.EOS_DIR)
        if config_dir:
            logger.debug(f"Environment EOS_DIR: '{config_dir}'")
            config_dir = Path(config_dir).resolve()
            if config_dir.exists():
                config_dirs.append(config_dir)
            else:
                logger.info(f"Environment EOS_DIR: '{config_dir}' does not exist.")

        # 4. User configuration directory
        config_dir = Path(user_config_dir(cls.APP_NAME, cls.APP_AUTHOR)).resolve()
        logger.debug(f"User config dir: '{config_dir}'")
        if config_dir.exists():
            config_dirs.append(config_dir)
        else:
            logger.info(f"User config dir: '{config_dir}' does not exist.")
            # EOS creates it with the configuration file, unless the user has no home directory.
            existing = next(parent for parent in config_dir.parents if parent.exists())
            if os.access(existing, os.W_OK):
                config_dirs.append(config_dir)

        # 5. Current working directory
        config_dir = Path.cwd()
        logger.debug(f"Current working dir: '{config_dir}'")
        if config_dir.exists():
            config_dirs.append(config_dir)
        else:
            logger.info(f"Current working dir: '{config_dir}' does not exist.")

        # Search for file
        for cdir in config_dirs:
            cfile = cdir.joinpath(cls.CONFIG_FILE_NAME)
            if cfile.exists():
                logger.debug(f"Found config file: '{cfile}'")
                return cfile, True

        # Return highest priority directory with standard file name appended
        default_config_dir = missing_config_dir or config_dirs[0]
        default_config_file = default_config_dir.joinpath(cls.CONFIG_FILE_NAME)
        logger.debug(f"No config file found. Defaulting to: '{default_config_file}'")
        return default_config_file, False

    @classmethod
    def _setup_config_file(cls) -> Path:
        """Setup config file.

        Creates an initial config file if it does not exist.

        Returns:
            config_file_path (Path): Path to config file
        """
        config_file_path, exists = cls._get_config_file_path()
        if (
            GeneralSettings._config_file_path
            and GeneralSettings._config_file_path != config_file_path
        ):
            debug_msg = (
                f"Config file changed from '{GeneralSettings._config_file_path}' to "
                f"'{config_file_path}'"
            )
            logger.debug(debug_msg)
        if not exists:
            # Create minimum config file
            try:
                config_file_path.parent.mkdir(parents=True, exist_ok=True)
                config_file_path.write_text(MINIMUM_CONFIG_CONTENT, encoding="utf-8")
            except Exception as exc:
                # Create minimum config in temporary config directory as last resort
                error_msg = (
                    f"Could not create minimum config file in {config_file_path.parent}: {exc}"
                )
                logger.error(error_msg)
                temp_dir = Path(tempfile.mkdtemp())
                info_msg = f"Using temporary config directory {temp_dir}"
                logger.info(info_msg)
                config_file_path = temp_dir / config_file_path.name
                config_file_path.write_text(MINIMUM_CONFIG_CONTENT, encoding="utf-8")

        # Remember config_dir and config file
        GeneralSettings._config_folder_path = config_file_path.parent
        GeneralSettings._config_file_path = config_file_path

        return config_file_path

    def _settings_data(self) -> Any:
        """Return the settings as JSON data for the file, see settings_file_data().

        With an unsaved GENETIC0, also the SoC age: there, the default of it is another one.
        """
        data = settings_file_data(self)
        if self._unsaved_genetic0_source() is not None:
            data.setdefault("optimization", {}).setdefault(
                "measurement_max_age_seconds", self.optimization.measurement_max_age_seconds
            )
        return data

    @classmethod
    def _unsaved_genetic0_source(cls) -> Optional[str]:
        """Return the source, e.g. the environment, if only such an unsaved one selects GENETIC0."""
        settings = {**cls._source_settings, "runtime": cls._runtime_settings}
        algorithms = {}
        for name in ("cli", "runtime", "env", "dotenv", "file", "init", "secrets"):
            optimization = settings.get(name, {}).get("optimization")
            if isinstance(optimization, dict) and "algorithm" in optimization:
                algorithms[name] = optimization["algorithm"]
        selecting = next(iter(algorithms), None)
        saved = [algorithms[name] for name in algorithms if name not in cls._unsaved_sources]
        if selecting not in cls._unsaved_sources or "GENETIC0" in saved:
            return None
        return selecting if algorithms[selecting] == "GENETIC0" else None

    @_one_at_a_time
    def to_config_json(self) -> str:
        """Serialize the configuration to a normalized JSON string.

        The serialization routine ensures that the resulting JSON:

        - Excludes computed fields.
        - Excludes fields set to their default values.
        - Excludes fields with value ``None``, unless it switches something off that is on by
            default.
        - Excludes values that only come from the command line, the environment, a dotenv
            file or secret files, e.g. tokens; the configuration file keeps its own value for
            them. Values set at runtime or changed since the last setup are included.
        - Uses field aliases.
        - Recursively removes empty dictionaries and lists, unless they differ from a missing
            setting, e.g. time windows that never allow a run.
        - Ensures that ``general.version`` is always present and set
            to the current application version.

        Returns:
            str: A normalized, human-readable JSON string representation
                of the configuration.

        Raises:
            TypeError: If the serialized configuration root is not a dictionary.
        """
        root: Any = self._settings_data()

        if isinstance(root, dict):
            sources = ConfigEOS._source_settings
            genetic0_source = self._unsaved_genetic0_source()
            saved = (sources.get("file"), sources.get("init"), ConfigEOS._runtime_settings)
            if any(
                isinstance(optimization := (settings or {}).get("optimization"), dict)
                and "measurement_max_age_seconds" in optimization
                for settings in saved
            ):
                genetic0_source = None  # The SoC age is not derived
            for name in ConfigEOS._unsaved_sources:
                unsaved = sources.get(name, {})
                if name == genetic0_source:
                    # It belongs to the source, like the algorithm it is derived from.
                    derived = {"measurement_max_age_seconds": GENETIC0_MEASUREMENT_MAX_AGE_SECONDS}
                    unsaved = {**unsaved, "optimization": {**derived, **unsaved["optimization"]}}
                _keep_out_of_config_file(
                    root,
                    unsaved,
                    ConfigEOS._built_settings_data,
                    sources.get("file"),
                    sources.get("init"),
                    ConfigEOS._runtime_settings,
                )

        # Remove empty values recursively
        cleaned_root = remove_empty(root)

        # Validate that root is a dictionary
        if not isinstance(cleaned_root, dict):
            raise TypeError(
                f"Configuration serialization error: root element must be a dictionary, "
                f"got {type(cleaned_root).__name__}"
            )

        # Ensure version is present and correct
        cleaned_root.setdefault("general", {})
        cleaned_root["general"]["version"] = __version__

        # Return pretty-printed JSON
        return json.dumps(
            cleaned_root,
            indent=4,
            sort_keys=True,
            ensure_ascii=False,
        )

    @classmethod
    def log_overridden_file_secrets(cls) -> None:
        """Warn about secrets in the configuration file that the environment provides, too.

        The file keeps them although they are not in use, e.g. in every backup of it.
        """
        file = cls._source_settings.get("file")
        paths = {
            path
            for source in ("env", "dotenv")
            for path in overridden_secrets(file, cls._source_settings.get(source))
        }
        for path in sorted(paths):
            logger.warning(
                f"The configuration file still holds a value for the secret '{path}', which the "
                "environment, a secret file or an add-on option provides. The value in the file is "
                'not used. To remove it, enter "" (two quotes) for the setting in EOSdash, '
                "save the configuration and restart EOS."
            )

    def log_unknown_environment(self, names: list[str]) -> None:
        """Warn about environment variables that are no current setting, e.g. a typing error.

        Args:
            names (list[str]): Names of environment variables, e.g. from secret files.
        """
        for name in names:
            if name in ENVIRONMENT_ONLY:
                continue
            path = name.removeprefix("EOS_").lower().replace("__", "/")
            try:
                self._validate_path_structure(path)
            except (IndexError, KeyError, TypeError, ValueError):
                logger.warning(f"{name} is not a current setting of EOS. Check the name.")

    @classmethod
    @_one_at_a_time
    def planning_block(cls) -> Optional[str]:
        """Return why EOS must not plan, None if it may.

        If the configuration file could not be migrated, the current settings lack its limits.
        """
        return cls._planning_block

    @_one_at_a_time
    def to_config_file(self) -> None:
        """Saves the current configuration to the configuration file.

        Also updates the configuration file settings. If the configuration file could not be
        loaded, a copy of it is kept as ``<stem>.unreadable.<timestamp>`` next to it.

        Raises:
            ValueError: If the configuration file path is not specified or can not be written to,
                or if the file could not be migrated.
            OSError: If the copy of a configuration file that could not be loaded fails.
        """
        config_file_path = self.general.config_file_path
        if not config_file_path:
            raise ValueError("Configuration file path unknown.")
        if ConfigEOS._planning_block is not None:
            raise ValueError(ConfigEOS._planning_block)
        config_json = self.to_config_json()
        if config_file_path.exists() and (
            ConfigEOS._config_file_load_error is not None
            or self._has_unloaded_syntax_error(config_file_path)
        ):
            # The current configuration does not hold the content of the file - keep it.
            unreadable_file_path = config_file_path.with_name(
                f"{config_file_path.stem}.unreadable.{to_datetime(as_string='YYYYMMDDHHmmss')}"
            )
            shutil.copy2(config_file_path, unreadable_file_path)
            logger.warning(
                f"Kept a copy of the configuration file that could not be loaded "
                f"as '{unreadable_file_path}'."
            )
        write_config_file(config_file_path, config_json)
        ConfigEOS._config_file_load_error = None
        # The file now holds the running configuration.
        ConfigEOS._config_file_in_use = True
        ConfigEOS._config_autosave = config_json
        ConfigEOS._config_file_content = config_json.encode("utf-8")
        ConfigEOS._config_not_saved = None
        logger.info(f"Saved configuration to '{config_file_path}'.")

    @staticmethod
    def _has_unloaded_syntax_error(config_file: Path) -> bool:
        """Whether the file was edited since EOS last read or saved it and is not valid JSON now.

        EOS has not tried to load such a file yet, so there is no load error.
        """
        try:
            content = config_file.read_bytes()
        except OSError:
            return False  # It can not be copied either, and an explicit save may still replace it
        if content == ConfigEOS._config_file_content:
            return False
        try:
            return not isinstance(json.loads(content.decode("utf-8")), dict)
        except ValueError:
            return True

    @staticmethod
    def _is_new_minimum_file(config_file: Optional[Path]) -> bool:
        """Whether the minimum file was created since EOS last read or saved the file.

        EOS and EOSdash create it if the file is missing. It holds no settings, so it is no edit.
        Only the exact text counts: a user may write the same data to go back to the defaults.
        """
        if config_file is None or ConfigEOS._config_file_content is None:
            return False
        try:
            content = config_file.read_bytes()
        except OSError:
            return False
        return (
            content == MINIMUM_CONFIG_CONTENT.encode("utf-8")
            and content != ConfigEOS._config_file_content
        )

    @_one_at_a_time
    def autosave(self) -> None:
        """Saves the current configuration if AUTOMATIC save mode is configured.

        Tries to avoid save operation if there are no changes between last and actual save.
        A configuration file that could not be loaded is never saved automatically: the current
        configuration fell back to the defaults and would replace the content of the file. Nor is a
        file that was edited since EOS last read or saved it: the edit would be lost.

        Raises:
            ValueError: See `to_config_file`.
            OSError: If the configuration file can not be read, so an edit may be in it.
        """
        if self.general.config_save_mode != ConfigSaveMode.AUTOMATIC:
            return
        not_loaded = ConfigEOS._config_file_load_error is not None
        if not_loaded and ConfigEOS._config_file_content is None:
            return  # EOS runs without the file, which was logged

        config_str = self.to_config_json()
        config_file_path = self.general.config_file_path
        is_new_minimum = self._is_new_minimum_file(config_file_path)
        if config_str == ConfigEOS._config_autosave and not is_new_minimum:
            return
        if (
            not is_new_minimum
            and ConfigEOS._config_file_content is not None
            and config_file_path is not None
            and config_file_path.exists()
            and (content := config_file_path.read_bytes()) != ConfigEOS._config_file_content
            # The same data is no edit, e.g. an editor added a line break at the end.
            and (
                (data := _file_data(content)) is None
                or data != _file_data(ConfigEOS._config_file_content)
            )
        ):
            if ConfigEOS._config_not_saved != (config_str, content):  # Not at every interval
                ConfigEOS._config_not_saved = (config_str, content)
                logger.warning(
                    f"The configuration file '{config_file_path}' was changed since EOS last read "
                    "or saved it. The current configuration is not saved automatically, so the "
                    "file is kept. Reload the file (POST /v1/config/reset or restart EOS), or "
                    "replace it by the current configuration (PUT /v1/config/file)."
                )
            return
        if not_loaded:
            if config_file_path is None or not config_file_path.exists():
                return
            # The edit that could not be loaded was undone: the file holds the settings in use.
            ConfigEOS._config_file_load_error = None
        self.to_config_file()

    def update(self) -> None:
        """Updates all configuration fields.

        This method updates all configuration fields using the following order for value retrieval:
            1. Runtime settings.
            2. Environment variables.
            3. EOS configuration file.
            4. Field default constants.

        The first non None value in priority order is taken.
        """
        self._setup()
