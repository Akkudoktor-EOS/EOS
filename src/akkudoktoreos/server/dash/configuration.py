import enum
import json
import re
from collections.abc import Sequence
from typing import Any, Dict, List, Optional, TypeVar, Union

import requests
from fasthtml.common import Select
from loguru import logger
from monsterui.franken import (
    Card,
    CardTitle,
    Div,
    Grid,
    LabelCheckboxX,
    Option,
)
from pydantic.fields import ComputedFieldInfo, FieldInfo
from pydantic_core import PydanticUndefined

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.readiness import hint_pv
from akkudoktoreos.core.pydantic import PydanticBaseModel
from akkudoktoreos.server.dash.components import (
    HTMX_INCLUDE,
    ConfigCard,
    ConfigSection,
    Error,
    Input,
    UpdateError,
)
from akkudoktoreos.server.dash.context import request_url_for
from akkudoktoreos.server.dash.eosstatus import eos_pvlib_cec_names, eos_server_address
from akkudoktoreos.server.dash.itemscard import ConfigItemsCard
from akkudoktoreos.server.dash.mapcard import ConfigMapCard
from akkudoktoreos.server.dash.translation import translate as tr
from akkudoktoreos.server.dash.uihints import (
    LAZY_OPTIONS_SOURCES,
    UI_HINTS,
    register_lazy_options_source,
    resolve_form_factory,
)
from akkudoktoreos.server.rest.secrets import is_secret_key, mask_value, redact

T = TypeVar("T")

# Latest configuration update results
# Dictionary of config names and associated dictionary with keys "value", "result", "error", "open".
config_update_latest: dict[str, dict[str, Optional[Union[str, bool]]]] = {}

# Current state of config displayed
config_visible: dict[str, dict] = {
    "config-visible-read-only": {
        "label": "Configuration (read-only)",
        "visible": False,
    },
}


def get_nested_value(
    dictionary: Union[Dict[str, Any], List[Any]],
    keys: Sequence[Union[str, int]],
    default: Optional[T] = None,
) -> Union[Any, T]:
    """Retrieve a nested value from a dictionary or list using a sequence of keys.

    Args:
        dictionary (Union[Dict[str, Any], List[Any]]): The nested dictionary or list to search.
        keys (Sequence[Union[str, int]]): A sequence of keys or indices representing the path to the desired value.
        default (Optional[T]): A value to return if the path is not found.

    Returns:
        Union[Any, T]: The value at the specified nested path, or the default value if not found.

    Raises:
        TypeError: If the input is not a dictionary or list, or if keys are not a sequence.
        KeyError: If a key is not found in a dictionary.
        IndexError: If an index is out of range in a list.
    """
    if not isinstance(dictionary, (dict, list)):
        raise TypeError("The first argument must be a dictionary or list")
    if not isinstance(keys, Sequence):
        raise TypeError("Keys must be provided as a sequence (e.g., list, tuple)")

    if not keys:
        return dictionary

    try:
        # Traverse the structure
        current = dictionary
        for key in keys:
            if isinstance(current, dict):
                current = current[str(key)]
            elif isinstance(current, list):
                current = current[int(key)]
            else:
                raise KeyError(f"Invalid key or index: {key}")
        return current
    except (KeyError, IndexError, TypeError):
        return default


def get_field_extra_dict(
    subfield_info: Union[FieldInfo, ComputedFieldInfo],
) -> Dict[str, Any]:
    """Extract json_schema_extra.

    Extract regardless of whether it is defined directly
    on the field (Pydantic v2) or inherited from v1 compatibility wrappers.
    Always returns a dictionary.
    """
    # Pydantic v2 location
    extra = getattr(subfield_info, "json_schema_extra", None)
    if isinstance(extra, dict):
        return extra

    # Pydantic v1 compatibility fallbacks
    fi = getattr(subfield_info, "field_info", None)
    if fi is not None:
        extra = getattr(fi, "json_schema_extra", None)
        if isinstance(extra, dict):
            return extra

    return {}


def get_description(
    subfield_info: Union[FieldInfo, ComputedFieldInfo],
    extra: Dict[str, Any],
) -> str:
    """Fetch description.

    Priority:
    1) json_schema_extra["description"]
    2) field_info.description
    3) empty string
    """
    if "description" in extra:
        return str(extra["description"])

    desc = getattr(subfield_info, "description", None)
    return str(desc) if desc is not None else ""


def get_deprecated(
    subfield_info: Union[FieldInfo, ComputedFieldInfo],
    extra: Dict[str, Any],
) -> Optional[Any]:
    """Fetch deprecated.

    Priority:
    1) json_schema_extra["deprecated"]
    2) field_info.deprecated
    3) None
    """
    if "deprecated" in extra:
        return extra["deprecated"]

    return getattr(subfield_info, "deprecated", None)


def get_scope(
    extra: Dict[str, Any],
) -> Optional[list[str]]:
    """Fetch x-scope.

    Returns the value of json_schema_extra["x-scope"] as a list of strings, or None if not set.
    """
    scope = extra.get("x-scope")
    if scope is None:
        return None
    if isinstance(scope, list):
        return [str(s) for s in scope]
    return [str(scope)]


def get_default_value(field_info: Union[FieldInfo, ComputedFieldInfo], regular_field: bool) -> Any:
    """Retrieve the default value of a field as a JSON-safe Python object.

    Handles both ``default`` and ``default_factory`` fields, and converts the
    resulting value to a JSON-safe representation before returning.  This
    covers all non-primitive default types encountered in the EOS config
    models: Pydantic model instances, lists of models, enums, ``Path``
    objects, and anything else that plain ``json.dumps`` would reject.

    For computed fields or fields with no default of any kind, a sentinel
    string is returned instead.

    Args:
        field_info: The field metadata from Pydantic.
        regular_field: ``True`` for a ``FieldInfo`` (regular field),
            ``False`` for a ``ComputedFieldInfo``.

    Returns:
        A JSON-safe Python object (dict, list, str, int, float, bool, or
        ``None``) representing the field default, or ``"N/A"`` when no
        meaningful default exists.
    """
    import pathlib

    if not regular_field or not isinstance(field_info, FieldInfo):
        return "N/A"

    # Resolve the raw default — prefer plain default, fall back to factory
    if field_info.default is not PydanticUndefined:
        val = field_info.default
    elif field_info.default_factory is not None:
        try:
            val = field_info.get_default(call_default_factory=True)
        except Exception:
            return ""
    else:
        return ""

    def _to_json_safe(v: Any) -> Any:
        """Recursively convert a value to a JSON-safe type."""
        if v is None or isinstance(v, (bool, int, float, str)):
            return v
        if isinstance(v, PydanticBaseModel):
            return v.model_dump(mode="json")
        if isinstance(v, enum.Enum):
            return v.value
        if isinstance(v, pathlib.PurePath):
            return str(v)
        if isinstance(v, dict):
            return {str(k): _to_json_safe(w) for k, w in v.items()}
        if isinstance(v, (list, tuple, set, frozenset)):
            return [_to_json_safe(item) for item in v]
        # Last resort: str() — at minimum json.dumps won't crash
        return str(v)

    return _to_json_safe(val)


def resolve_nested_types(field_type: Any, parent_types: list[str]) -> list[tuple[Any, list[str]]]:
    """Resolve nested types within a field and return their structure.

    Args:
        field_type (Any): The type of the field to resolve.
        parent_types (List[str]): A list of parent type names.

    Returns:
        List[tuple[Any, List[str]]]: A list of tuples containing resolved types and their parent hierarchy.
    """
    resolved_types: list[tuple[Any, list[str]]] = []

    origin = getattr(field_type, "__origin__", field_type)
    if origin is Union:
        for arg in getattr(field_type, "__args__", []):
            if arg is not type(None):
                resolved_types.extend(resolve_nested_types(arg, parent_types))
    else:
        resolved_types.append((field_type, parent_types))

    return resolved_types


def create_config_details(
    model: type[PydanticBaseModel] | type[ConfigEOS], values: dict, values_prefix: list[str] = []
) -> dict[str, dict]:
    """Generate configuration details based on provided values and model metadata.

    Args:
        model: An EOS model or the top-level settings class to extract configuration from.
        values (dict): A dictionary containing the current configuration values.
        values_prefix (list[str]): A list of parent type names that prefixes the model values in the values.

    Returns:
        dict[dict]: A dictionary of configuration details, each represented as a dictionary.
    """
    config_details: dict[str, dict] = {}

    def extract_nested_models(
        subfield_info: Union[ComputedFieldInfo, FieldInfo],
        parent_types: list[str],
        visited: frozenset,
    ) -> None:
        nonlocal values, values_prefix
        regular_field = isinstance(subfield_info, FieldInfo)
        subtype = (
            subfield_info.annotation
            if isinstance(subfield_info, FieldInfo)
            else subfield_info.return_type
        )

        nested_types = resolve_nested_types(subtype, [])
        found_basic = False
        for nested_type, nested_parent_types in nested_types:
            if not isinstance(nested_type, type) or not issubclass(nested_type, PydanticBaseModel):
                if found_basic:
                    continue
                extra = get_field_extra_dict(subfield_info)

                config: dict[str, Optional[Any]] = {}
                config["name"] = ".".join(values_prefix + parent_types)
                config["value"] = json.dumps(
                    get_nested_value(values, values_prefix + parent_types, "<unknown>")
                )
                config["default"] = json.dumps(get_default_value(subfield_info, regular_field))
                config["description"] = get_description(subfield_info, extra)
                config["deprecated"] = get_deprecated(subfield_info, extra)
                config["scope"] = get_scope(extra)
                if isinstance(subfield_info, ComputedFieldInfo):
                    config["read-only"] = "ro"
                    type_description = str(subfield_info.return_type)
                else:
                    config["read-only"] = "rw"
                    type_description = str(subfield_info.annotation)
                config["type"] = (
                    type_description.replace("typing.", "")
                    .replace("pathlib.", "")
                    .replace("NoneType", "None")
                    .replace("<class 'float'>", "float")
                )
                config_details[str(config["name"])] = config
                found_basic = True
            else:
                if nested_type in visited:
                    # Genuine cycle along this path (self-referential model) — stop
                    # recursing here, but do NOT block sibling branches elsewhere.
                    continue
                new_parent_types = parent_types + nested_parent_types
                new_visited = visited | {nested_type}
                for nested_field_name, nested_field_info in list(
                    nested_type.model_fields.items()
                ) + list(nested_type.model_computed_fields.items()):
                    extract_nested_models(
                        nested_field_info,
                        new_parent_types + [nested_field_name],
                        new_visited,
                    )

    for field_name, field_info in list(model.model_fields.items()) + list(
        model.model_computed_fields.items()
    ):
        extract_nested_models(field_info, [field_name], frozenset())

    return config_details


def get_config(eos_host: str, eos_port: Union[str, int]) -> dict[str, Any]:
    """Fetch configuration data from the specified EOS server.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.

    Returns:
        dict[str, Any]: A dict of configuration data. Empty if EOS does not deliver it.
    """
    server = f"http://{eos_host}:{eos_port}"

    # Get current configuration from server
    try:
        result = requests.get(f"{server}/v1/config", timeout=10)
        result.raise_for_status()
        config = result.json()
    except requests.exceptions.HTTPError as e:
        config = {}
        try:
            detail = result.json().get("detail", result.text)
        except (ValueError, AttributeError):
            detail = result.text
        warning_msg = f"Can not retrieve configuration from {server}: {e}, {detail}"
        logger.warning(warning_msg)
    except requests.exceptions.RequestException as e:
        config = {}
        logger.warning(f"Can not retrieve configuration from {server}: {e}")

    return config


def config_matches_search(config: dict[str, Any], search: str) -> bool:
    """Tell whether a configuration card matches the text of the search box.

    The text matches when it is part of the name, description, type or value of the card.
    Capital letters and spaces around the text do not matter.
    An empty text matches every card.

    Args:
        config (dict[str, Any]): Configuration details of the value that
            ``create_config_details`` creates.
        search (str): The text of the search box that a person typed.

    Returns:
        bool: True when the card matches the search text.
    """
    term = search.strip().lower()
    if not term:
        return True

    texts = (config["name"], config["description"], config["type"], config["value"])
    return any(term in text.lower() for text in texts)


# ---------------------
# Lazy Options Handling
# ---------------------


def _fetch_cec_names(kind: str) -> tuple[str, ...]:
    """Fetch CEC module or inverter names from the EOS server.

    Cached per kind for the EOSdash process lifetime — the CEC database
    is static.

    Args:
        kind: "modules" or "inverters".
    """
    global eos_server_address, eos_pvlib_cec_names

    if kind in eos_pvlib_cec_names:
        # Already cached
        return eos_pvlib_cec_names[kind]

    if eos_server_address is None:
        logger.warning(
            f"EOS server address not yet known: `{eos_server_address}`; cannot fetch CEC {kind}"
        )
        return ()
    host, port = eos_server_address
    # host = "127.0.0.1"
    # port = 8503
    server = f"http://{host}:{port}"
    path = f"/v1/prediction/pvforecast/pvlib/{kind}"
    try:
        result = requests.get(f"{server}{path}", timeout=10)
        result.raise_for_status()
        data = result.json()
        names = tuple(data) if isinstance(data, list) else tuple(data.keys())
        eos_pvlib_cec_names[kind] = names
    except requests.exceptions.RequestException as e:
        logger.warning(f"Can not retrieve CEC {kind} from {server}: {e}")
        return ()

    logger.info(f"Fetched CEC {kind}")

    return names


def _cec_modules_source() -> list[str]:
    return list(_fetch_cec_names("modules"))


def _cec_inverters_source() -> list[str]:
    return list(_fetch_cec_names("inverters"))


register_lazy_options_source("pvlib.modules", _cec_modules_source)
register_lazy_options_source("pvlib.inverters", _cec_inverters_source)


def config_options(
    options_source: str, search: str, select_id: str, name: str, current: str
) -> Select:
    """Return a filtered, capped <select> fragment for a select_lazy field."""
    source = LAZY_OPTIONS_SOURCES.get(options_source)
    all_values = source() if source else []

    search_l = (search or "").strip().lower()
    matches = [v for v in all_values if search_l in v.lower()] if search_l else all_values
    matches = matches[:50]  # hard cap regardless of source size

    if current and current not in matches:
        # keep the current selection visible even if it doesn't match
        # the active filter, so switching searches never silently loses it
        matches = [current] + matches

    return Select(
        *[Option(v, value=v, selected=(v == current)) for v in matches],
        id=select_id,
        name=name,
        required=True,
        cls="border rounded px-3 py-2 w-full",
    )


# -----------------------------------
# Configuration Visual Representation
# -----------------------------------


def remember_eos_server(eos_host: str, eos_port: Union[str, int]) -> None:
    """Remember the address of the EOS server for the lazily loaded options of config values."""
    global eos_server_address
    eos_server_address = (eos_host, int(eos_port))


def _without_secrets(key: str, value: Any, value_text: str) -> str:
    """Text of a submitted configuration value that may be shown to other visitors.

    Args:
        key (str): Name of the configuration value.
        value (Any): The submitted value.
        value_text (str): The submitted text of the value.

    Returns:
        str: The text if there is no secret in it. Otherwise the text with masked secrets, which
            EOS ignores if it is submitted again. Empty if the secrets can not be told apart, as
            the text is not valid JSON.
    """
    name = key.replace("/", ".").rsplit(".", 1)[-1]
    if is_secret_key(name) and not isinstance(value, (dict, list)):
        masked = mask_value(name, value)
        return value_text if masked == value else str(masked)
    if isinstance(value, (dict, list)):
        masked = redact(value)
        return value_text if masked == value else json.dumps(masked)
    if any(is_secret_key(word) for word in re.findall(r"\w+", value_text)):
        return ""
    return value_text


class EntryChanged(ValueError):
    """The value or entry to change is not the one shown any more: it changed meanwhile."""


def config_update(eos_host: str, eos_port: Union[str, int], data: dict) -> None:
    """Set a configuration value on the EOS server.

    The result is remembered in ``config_update_latest``, so that the configuration card of the
    value shows the error, if any, and stays open when the page is rendered again. All visitors
    share it, so secrets are never remembered.

    A form that builds the new value from the value it shows, e.g. a list with one item more,
    also sends that shown value as JSON text in ``shown``. The value is then set only if it is
    still the one shown, with the ``ETag`` of the value read, so nothing changed elsewhere
    meanwhile is lost. Otherwise nothing is changed and the card shows the value as it is.

    A text form sends the value it was opened with in ``current`` instead. The check is the same,
    but the card keeps the submitted text after an error.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.
        data (dict): Request data with the config name in ``key``, the new value in ``value`` and
            optionally the value the form showed in ``shown`` or ``current``.
    """
    key = data["key"]
    value_json_str: str = data.get("value", "")
    try:
        value = json.loads(value_json_str)
    except Exception:
        if value_json_str in ("None", "none", "Null", "null"):
            value = None
        else:
            value = value_json_str
    shown_value = _without_secrets(key, value, value_json_str)

    secret = shown_value != value_json_str
    shown_text = data.get("shown")
    if shown_text is not None:
        # The card shows the value as it is after the change, not one built from an old one
        shown_value = ""
    else:
        shown_text = data.get("current")

    error = None
    config = None
    server = f"http://{eos_host}:{eos_port}"
    path = key.replace(".", "/")
    response = None
    try:
        url = f"{server}/v1/config/{path}"
        if shown_text is None:
            response = requests.put(url, json=value, timeout=10)
        else:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
            if not (tag := response.headers.get("ETag")):
                raise ValueError("EOS can not change it safely, update EOS.")
            if response.json() != json.loads(shown_text):
                raise EntryChanged(
                    "It was changed meanwhile, nothing was changed. Check it and try again."
                )
            response = requests.put(url, json=value, headers={"If-Match": tag}, timeout=10)
        if response.status_code == 412:
            raise EntryChanged(
                "It was changed meanwhile, nothing was changed. Check it and try again."
            )
        response.raise_for_status()
        config = response.json()
    except (EntryChanged, ValueError) as exc:
        error = f"Can not set {key}: {exc}"
    except requests.exceptions.HTTPError as err:
        error = _update_error(key, server, err, response, value, secret)
    except requests.exceptions.RequestException as exc:
        error = _no_answer_error(key, exc)
    _remember_update(key, error, config, shown_value)


def changed_group(
    group: Any,
    items: bool,
    action: str,
    entry_key: Optional[str],
    entry: Any,
    change: Optional[dict[str, Any]] = None,
) -> Any:
    """Return a group of configuration entries with one entry added, deleted or changed.

    Args:
        group (Any): The group as it is now: a map of entries by key, or a list of items.
            None is an empty group.
        items (bool): Whether the group is a list of items, not a map of entries by key.
        action (str): ``add_entry`` or ``delete_entry``, or for a list ``change_entry``.
        entry_key (Optional[str]): Key of the entry in a map; index of the item in a list.
            Not needed to add an item to a list.
        entry (Any): The entry to add, or for a list the item to delete or change as it was shown.
        change (Optional[dict[str, Any]]): The fields to set in the item to change.

    Returns:
        Any: The group with the change. Every other entry stays as it is now.

    Raises:
        ValueError: If the key is missing or not possible, or the action is unknown.
        EntryChanged: If the entry to delete is not there any more, or the item to delete or
            change is no longer the one at its index.
    """
    if not items:
        entries = dict(group or {})
        if not entry_key:
            raise ValueError("The name of the entry is missing.")
        if action == "add_entry":
            if "." in entry_key or "/" in entry_key:
                # Both separate the parts of a configuration name.
                raise ValueError(
                    f"The name '{entry_key}' contains a dot or a slash. Choose a name without them."
                )
            entries[entry_key] = entry
        elif action == "delete_entry":
            if entry_key not in entries:
                raise EntryChanged(
                    f"'{entry_key}' is not there any more, nothing was deleted. "
                    "Check the current entries."
                )
            del entries[entry_key]
        else:
            raise ValueError(f"Unknown change '{action}'.")
        return entries
    listed = list(group or [])
    if action == "add_entry":
        return [*listed, entry]
    if action not in ("delete_entry", "change_entry"):
        raise ValueError(f"Unknown change '{action}'.")
    index = int(entry_key) if entry_key is not None and entry_key.isdigit() else -1
    if not 0 <= index < len(listed) or listed[index] != entry:
        raise EntryChanged(
            "The list was changed meanwhile, nothing was "
            f"{'deleted' if action == 'delete_entry' else 'changed'}. Check the current items."
        )
    if action == "change_entry":
        return [*listed[:index], {**listed[index], **(change or {})}, *listed[index + 1 :]]
    return listed[:index] + listed[index + 1 :]


def config_entry_change(
    eos_host: str, eos_port: Union[str, int], data: dict
) -> list[Any] | dict[str, Any] | None:
    """Add, delete or change one entry of a group of configuration values on the EOS server.

    The group is read as it is now and changed by this one entry, so entries that were added or
    changed elsewhere since the page was shown are kept. The change is sent with the ``ETag`` of
    the value read: if the group changes in between, EOS refuses it and nothing changes. Without
    an ``ETag``, e.g. from an older EOS, nothing is changed.

    The group itself is never remembered for the card: its editor shows the group as it is.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.
        data (dict): Request data: the config name in ``key``, the change in ``action``
            (``add_entry``, ``delete_entry`` or ``change_entry``), and ``entry_key``, ``entry``
            and ``change`` as needed by ``changed_group``. ``entry`` and ``change`` are JSON text.

    Returns:
        list[Any] | dict[str, Any] | None: The group before the change if the write's outcome is
            uncertain (no answer, an invalid answer or a server error). A null group is represented
            as an empty list or mapping. Otherwise None.
    """
    key = data["key"]
    server = f"http://{eos_host}:{eos_port}"
    path = key.replace(".", "/")
    error = None
    config = None
    secret = False
    response = None
    hint = UI_HINTS.get(key)
    before_write = None
    uncertain_group = None
    try:
        entry_text = data.get("entry")
        entry = json.loads(entry_text) if entry_text else None
        change_text = data.get("change")
        change = json.loads(change_text) if change_text else None
        response = requests.get(f"{server}/v1/config/{path}", timeout=10)
        response.raise_for_status()
        if not (tag := response.headers.get("ETag")):
            raise ValueError("EOS can not change it safely, update EOS.")
        current_group = response.json()
        group_type = list if hint is not None and hint.form == "items" else dict
        if current_group is not None and not isinstance(current_group, group_type):
            raise ValueError("The configuration group has an unexpected type.")
        group = changed_group(
            current_group,
            hint is not None and hint.form == "items",
            data["action"],
            data.get("entry_key"),
            entry,
            change,
        )
        group_text = json.dumps(group)
        secret = _without_secrets(key, group, group_text) != group_text
        before_write = (
            current_group
            if current_group is not None
            else ([] if hint is not None and hint.form == "items" else {})
        )
        response = requests.put(
            f"{server}/v1/config/{path}", json=group, headers={"If-Match": tag}, timeout=10
        )
        if response.status_code == 412:
            error = f"{key} was changed meanwhile, nothing was changed. Check it and try again."
        else:
            response.raise_for_status()
            try:
                config = response.json()
                if not isinstance(config, dict) or not isinstance(
                    get_nested_value(config, key.split(".")), type(group)
                ):
                    raise ValueError("Invalid configuration response")
            except ValueError:
                uncertain_group = before_write
                raise ValueError(
                    "EOS returned an invalid answer; the change may have succeeded. "
                    "Check the configuration."
                ) from None
    except (EntryChanged, ValueError) as exc:
        error = f"Can not change {key}: {exc}"
    except requests.exceptions.HTTPError as err:
        if before_write is not None and response is not None and response.status_code >= 500:
            uncertain_group = before_write
            error = (
                f"EOS returned a server error for {key}; the change may have succeeded. "
                "Check the configuration."
            )
        else:
            error = _update_error(key, server, err, response, None, secret)
    except requests.exceptions.RequestException as exc:
        error = _no_answer_error(key, exc)
        uncertain_group = before_write
    _remember_update(key, error, config, "")
    return uncertain_group


def _no_answer_error(key: str, exc: Exception) -> str:
    """Message of a configuration change that EOS did not answer: it may be in effect."""
    return f"EOS did not answer. Check whether {key} was changed: {exc}"


def _update_error(
    key: str,
    server: str,
    err: Exception,
    response: Any,
    value: Any,
    secret: bool,
) -> str:
    """Message of a configuration change that EOS refused.

    Args:
        key (str): Name of the configuration value.
        server (str): Address of the EOS server.
        err (Exception): The HTTP error.
        response (Any): The response of EOS.
        value (Any): The value sent, shown if EOS gives no details.
        secret (bool): Whether the value may contain a secret: then no details are shown.

    Returns:
        str: The message.
    """
    try:
        # Try to get 'detail' from the JSON response
        detail = response.json().get(
            "detail", f"No error details for value '{value}' '{response.text}'"
        )
    except ValueError:
        # Response is not JSON
        detail = f"No error details for value '{value}' '{response.text}'"
    if secret:
        # The details may contain the value
        detail = "the details are not shown, as the value contains a secret"
    return f"Can not set {key} on {server}: {err}, {detail}"


def _remember_update(key: str, error: Optional[str], config: Any, shown_value: str) -> None:
    """Remember the result of a configuration change for the card of the value.

    Args:
        key (str): Name of the configuration value.
        error (Optional[str]): The error, if any.
        config (Any): The configuration after the change, if it succeeded.
        shown_value (str): The submitted value, with secrets masked, to show if EOS rejected it.
    """
    # Mark all updates as closed
    for k in config_update_latest:
        config_update_latest[k]["open"] = False
    # Remember this update as latest one
    config_update_latest[key] = {
        "error": error,
        "result": config,
        # After success, the edit field follows the configuration read from EOS.
        "value": shown_value if error is not None else "",
        "open": True,
    }


def config_card(
    config: dict[str, Any], config_details: dict[str, dict], notice: Optional[str] = None
) -> Optional[Card]:
    """Create the card to show and update a configuration value.

    Args:
        config (dict[str, Any]): Configuration details of the value, as created by
            ``create_config_details``.
        config_details (dict[str, dict]): Configuration details of all values.
        notice (Optional[str], optional): Optional non-blocking notice shown on the card.

    Returns:
        Optional[Card]: The card, or None if the configuration value is deprecated.
    """
    if config["deprecated"]:
        return None

    update_error = config_update_latest.get(config["name"], {}).get("error")
    update_value = config_update_latest.get(config["name"], {}).get("value")
    update_open = config_update_latest.get(config["name"], {}).get("open")

    # Make mypy happy - should never trigger
    if (
        not isinstance(update_error, (str, type(None)))
        or not isinstance(update_value, (str, type(None)))
        or not isinstance(update_open, (bool, type(None)))
    ):
        error_msg = "update_error or update_value or update_open of wrong type."
        logger.error(error_msg)
        raise TypeError(error_msg)

    hint = UI_HINTS.get(config["name"])

    if hint and hint.form == "items":
        return ConfigItemsCard(
            config=config,
            hint=hint,
            config_details=config_details,
            config_update_latest=config_update_latest,
            create_config_details=create_config_details,
        )
    if hint and hint.form == "map_items":
        return ConfigMapCard(
            config=config,
            hint=hint,
            config_details=config_details,
            config_update_latest=config_update_latest,
            create_config_details=create_config_details,
        )
    update_form_factory = resolve_form_factory(hint, config_details) if hint else None
    return ConfigCard(
        config["name"],
        config["type"],
        config["read-only"],
        config["value"],
        config["default"],
        config["description"],
        config["deprecated"],
        config["scope"],
        update_error,
        update_value,
        update_open,
        update_form_factory,
        notice=notice,
    )


def Configuration(
    eos_host: str,
    eos_port: Union[str, int],
    data: Optional[dict] = None,
) -> Div:
    """Create a visual representation of the configuration.

    Args:
        eos_host (str): The hostname of the EOS server.
        eos_port (Union[str, int]): The port of the EOS server.
        data (Optional[dict], optional): The search text in ``search``, and the data of a
            config action (``visible`` or ``update``). Defaults to None.

    Returns:
        Div: The Config page with its sections and cards.
    """
    global config_visible
    dark = False

    # Remember for usage
    remember_eos_server(eos_host, eos_port)

    if data and data.get("action", None):
        if data.get("dark", None) == "true":
            dark = True
        if data["action"] == "visible":
            renderer = data.get("renderer", None)
            if renderer:
                config_visible[renderer]["visible"] = bool(data.get(f"{renderer}-visible", False))
        elif data["action"] == "update":
            config_update(eos_host, eos_port, data)
        elif data["action"] in ("add_entry", "delete_entry"):
            config_entry_change(eos_host, eos_port, data)

    # (Re-)read configuration details to be shure we display actual data
    config = get_config(eos_host, eos_port)
    if not config:
        # get_config() logs the error and returns nothing
        latest = config_update_latest.get(str(data.get("key"))) if data else None
        return Div(
            Error(
                tr(
                    "Can not read the configuration from '{eos_host}': {e}",
                    eos_host=eos_host,
                    e="no configuration",
                )
            ),
            UpdateError(str(latest["error"])) if latest and latest["error"] else None,
            # A search swaps the element with this id. So the error takes the place of the cards.
            id="config-sections",
            cls="space-y-4",
        )

    # Process configuration data
    pv_hints = hint_pv(config)
    card_notices = {"pvforecast.provider": pv_hints[0]} if pv_hints else {}
    config_details = create_config_details(ConfigEOS, config)

    # Configuration search
    search_text = str(data.get("search") or "") if data else ""

    SearchBar = Card(
        Input(
            placeholder=tr("Search configuration… (name, description, type)"),
            name="search",
            # The forms of the page include the box through its id.
            id="config-search",
            value=search_text,
            # The browser would put an older text back into the box, next to the cards of the address
            autocomplete="off",
            hx_get=request_url_for("/eosdash/configuration"),
            hx_push_url="true",
            hx_trigger="keyup changed delay:250ms",
            # A search swaps only the cards. The box stays in the page and keeps every key
            # while a person types. A newer search replaces one that is on its way.
            hx_target="#config-sections",
            hx_swap="outerHTML",
            hx_select="#config-sections",
            hx_sync="this:replace",
            # htmx keeps the attribute `value` of the box for the history of the browser. The
            # attribute does not change while a person types. htmx saves the page when the next
            # answer comes. A write on each key would save the newer text next to the older cards.
            # So the write follows an answer. Then Back shows the text that fits the cards.
            # htmx triggers `htmx:afterOnLoad` also for an answer with the status 400 or more. It
            # swaps nothing then, nor for an answer that is out of date. The address names the
            # search only if its cards show. So the box compares the address first.
            **{
                "hx-on::after-on-load": (
                    "const text = event.detail.requestConfig.parameters.search; "
                    "if (new URLSearchParams(location.search).get('search') === text) "
                    "this.setAttribute('value', text)"
                ),
                # A menu tab can replace the page while a search is on its way. Its late answer
                # would put the address of the search over the address of that tab.
                "hx-on::before-cleanup-element": "htmx.trigger(this, 'htmx:abort')",
            },
            hx_vals='js:{ "dark": window.matchMedia("(prefers-color-scheme: dark)").matches }',
            cls="w-full border rounded px-3 py-2",
        )
    )

    ConfigMenu = Card(
        # CheckboxGroup to toggle config data visibility
        Grid(
            *[
                LabelCheckboxX(
                    label=tr(config_visible[renderer]["label"]),
                    id=f"{renderer}-visible",
                    name=f"{renderer}-visible",
                    value="true",
                    checked=config_visible[renderer]["visible"],
                    hx_post=request_url_for("/eosdash/configuration"),
                    hx_target="#page-content",
                    hx_swap="innerHTML",
                    hx_vals='js:{ "action": "visible", "renderer": '
                    + '"'
                    + f"{renderer}"
                    + '", '
                    + '"dark": window.matchMedia("(prefers-color-scheme: dark)").matches '
                    + "}",
                    hx_include=HTMX_INCLUDE,
                    # lbl_cls=f"text-{solution_color[renderer]}",
                )
                for renderer in list(config_visible.keys())
            ],
            cols=4,
        ),
        header=CardTitle(tr("Choose What's Shown")),
    )

    # find some special configuration values
    try:
        max_planes = int(config_details["pvforecast.max_planes"]["value"])
    except Exception:
        max_planes = 0
    logger.debug(f"max_planes: {max_planes}")

    try:
        homeassistant_entity_ids = json.loads(
            config_details["adapter.homeassistant.homeassistant_entity_ids"]["value"]
        )
    except Exception:
        homeassistant_entity_ids = []
    logger.debug(f"homeassistant_entity_ids: {homeassistant_entity_ids}")

    eos_solution_entity_ids = []
    try:
        eos_solution_entity_ids = json.loads(
            config_details["adapter.homeassistant.eos_solution_entity_ids"]["value"]
        )
    except Exception:
        eos_solution_entity_ids = []
    logger.debug(f"eos_solution_entity_ids {eos_solution_entity_ids}")

    eos_device_instruction_entity_ids = []
    try:
        eos_device_instruction_entity_ids = json.loads(
            config_details["adapter.homeassistant.eos_device_instruction_entity_ids"]["value"]
        )
    except Exception:
        eos_device_instruction_entity_ids = []
    logger.debug(f"eos_device_instruction_entity_ids {eos_device_instruction_entity_ids}")

    devices_measurement_keys = []
    try:
        devices_measurement_keys = json.loads(config_details["devices.measurement_keys"]["value"])
    except Exception:
        devices_measurement_keys = []
    logger.debug(f"devices_measurement_keys {devices_measurement_keys}")

    # build visual representation
    sections: dict[str, dict[str, Any]] = {}

    # Fill sections with config cards
    for config_key in sorted(config_details.keys()):
        config = config_details[config_key]
        category = config["name"].split(".")[0]

        if (
            # Do not display read only values
            not config_visible["config-visible-read-only"]["visible"]
            and config["read-only"] != "rw"
        ):
            continue

        if not config_matches_search(config, search_text):
            continue

        card = config_card(config, config_details, notice=card_notices.get(config["name"]))
        if card is None:
            continue

        sections.setdefault(category, {})[config["name"]] = card

    section_components = []

    for category in sorted(sections.keys()):
        # Open if searching OR if last update touched this category — including
        # updates on deeply nested sub-fields (e.g. pvforecast.planes.2.module_model)
        # whose full dotted name never appears as a key in the outer config_details
        # dict, since that dict only holds top-level model fields. ConfigItemsCard
        # resolves per-item sub-fields internally via its own create_config_details
        # call, so we must match against config_update_latest's own keys instead.
        open_section = bool(search_text.strip())

        if not open_section:
            open_section = any(
                info.get("open")
                for key, info in config_update_latest.items()
                if key == category or key.startswith(f"{category}.")
            )

        cards: list[Card] = []
        for name, card in sections[category].items():
            if name.rsplit(".", 1)[-1] == "provider":
                # Make provider the first config item in category
                cards.insert(0, card)
            else:
                cards.append(card)

        section_components.append(ConfigSection(category, *cards, open=open_section))

    # The search can hide the card that shows the error of this change
    changed_key = str(data.get("key")) if data and data.get("action") else ""
    hidden_error = config_update_latest.get(changed_key, {}).get("error")
    if any(
        f"{changed_key}.".startswith(f"{name}.") for cards in sections.values() for name in cards
    ):
        hidden_error = None

    return Div(
        Grid(
            ConfigMenu,
            SearchBar,
        ),
        UpdateError(str(hidden_error)) if hidden_error else None,
        Div(*section_components, id="config-sections", cls="space-y-4"),
        cls="space-y-4",
    )
