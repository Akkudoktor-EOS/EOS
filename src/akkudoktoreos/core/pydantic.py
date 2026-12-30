"""Module for managing and serializing Pydantic-based models with custom support.

This module provides classes that extend Pydantic’s functionality to include robust handling
of `pendulum.DateTime` fields, offering seamless serialization and deserialization into ISO 8601 format.
These enhancements facilitate the use of Pydantic models in applications requiring timezone-aware
datetime fields and consistent data serialization.

Key Features:

- Custom type adapter for `pendulum.DateTime` fields with automatic serialization to ISO 8601 strings.
- Utility methods for converting models to and from dictionaries and JSON strings.
- Validation tools for maintaining data consistency, including specialized support for
  pandas DataFrames and Series with datetime indexes.

"""

import contextlib
import inspect
import json
import uuid
import weakref
from contextvars import ContextVar
from copy import deepcopy
from typing import (
    Annotated,
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Self,
    Type,
    TypeVar,
    Union,
    cast,
    get_args,
    get_origin,
)
from zoneinfo import ZoneInfo

import pandas as pd
from loguru import logger
from pandas.api.types import is_datetime64_any_dtype
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    GetPydanticSchema,
    PrivateAttr,
    RootModel,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.fields import ComputedFieldInfo, FieldInfo

from akkudoktoreos.utils.datetimeutil import (
    DateTime,
    Duration,
    to_datetime,
    to_duration,
    to_timezone,
)

# Global weakref dictionary to hold external state per model instance
# Used as a workaround for PrivateAttr not working in e.g. Mixin Classes
_model_private_state: "weakref.WeakKeyDictionary[Union[PydanticBaseModel, PydanticModelNestedValueMixin], Dict[str, Any]]" = weakref.WeakKeyDictionary()


def deep_merge(source_data: Any, update_data: Any) -> Any:
    """Merge two data structures recursively.

    Values in update_data (including None) override source values.
    Nested dictionaries are merged recursively.
    Lists in update_data replace source lists entirely.

    Args:
        source_data (Any): Data to merge into.
        update_data (Any): Data to merge from.

    Returns:
        Any: The merged data.
    """
    if isinstance(source_data, dict) and isinstance(update_data, dict):
        merged = dict(source_data)
        for key, update_value in update_data.items():
            if key in merged:
                merged[key] = deep_merge(merged[key], update_value)
            else:
                merged[key] = update_value
        return merged

    # If both are lists, replace source list with update list
    if isinstance(source_data, list) and isinstance(update_data, list):
        return update_data

    # For other types or if update_data is None, override source_data
    return update_data


def merge_models(source: BaseModel, update_dict: dict[str, Any]) -> dict[str, Any]:
    """Merge a Pydantic model instance with an update dictionary.

    Values in update_dict (including None) override source values.
    Nested dictionaries are merged recursively.
    Lists in update_dict replace source lists entirely.

    Computed fields are excluded from the source model because they represent
    derived state rather than configuration input.

    Args:
        source (BaseModel): Pydantic model instance serving as the source.
        update_dict (dict[str, Any]): Dictionary with updates to apply.

    Returns:
        dict[str, Any]: Merged dictionary representing combined model data.
    """
    source_dict = source.model_dump(
        exclude_unset=True,
        exclude_computed_fields=True,
    )
    merged_result = deep_merge(source_dict, deepcopy(update_dict))
    return merged_result


class PydanticModelNestedValueMixin:
    """A mixin providing methods to get, set and track nested values within a Pydantic model.

    The methods use a '/'-separated path to denote the nested values.
    Supports handling `Optional`, `List`, and `Dict` types, ensuring correct initialization of
    missing attributes.


    Example:
        class Address(PydanticBaseModel):
            city: str

        class User(PydanticBaseModel):
            name: str
            address: Address

        def on_city_change(old, new, path):
            print(f"{path}: {old} -> {new}")

        user = User(name="Alice", address=Address(city="NY"))
        user.track_nested_value("address/city", on_city_change)
        user.set_nested_value("address/city", "LA")  # triggers callback

    """

    def track_nested_value(self, path: str, callback: Callable[[Any, str, Any, Any], None]) -> None:
        """Register a callback for a specific path (or subtree).

        Callback triggers if set path is equal or deeper.

        Args:
            path (str): '/'-separated path to track.
            callback (callable): Function called as callback(model_instance, set_path, old_value, new_value).
        """
        try:
            self._validate_path_structure(path)
            pass
        except Exception as e:
            raise ValueError(f"Path '{path}' is invalid: {e}")
        path = path.strip("/")
        # Use private data workaround
        # Should be:
        #  _nested_value_callbacks: dict[str, list[Callable[[str, Any, Any], None]]]
        #   = PrivateAttr(default_factory=dict)
        nested_value_callbacks = get_private_attr(self, "nested_value_callbacks", dict())
        if path not in nested_value_callbacks:
            nested_value_callbacks[path] = []
        nested_value_callbacks[path].append(callback)
        set_private_attr(self, "nested_value_callbacks", nested_value_callbacks)

        logger.debug("Nested value callbacks {}", nested_value_callbacks)

    def _validate_path_structure(self, path: str) -> None:
        """Validate that a '/'-separated path is structurally valid for this model.

        Checks that each segment of the path corresponds to a field or index in the model's type structure,
        without requiring that all intermediate values are currently initialized. This method is intended
        to ensure that the path could be valid for nested access or assignment, according to the model's
        class definition.

        Args:
            path (str): The '/'-separated attribute/index path to validate (e.g., "address/city" or "items/0/value").

        Raises:
            ValueError: If any segment of the path does not correspond to a valid field in the model,
                or an invalid transition is made (such as an attribute on a non-model).

        Example:
            .. code-block:: python

                class Address(PydanticBaseModel):
                    city: str

                class User(PydanticBaseModel):
                    name: str
                    address: Address

                user = User(name="Alice", address=Address(city="NY"))
                user._validate_path_structure("address/city")  # OK
                user._validate_path_structure("address/zipcode")  # Raises ValueError

        """
        path_elements = path.strip("/").split("/")
        # The model we are currently working on
        model: Any = self
        # The model we get the type information from. It is a pydantic BaseModel
        parent: BaseModel = model
        # The field that provides type information for the current key
        # Fields may have nested types that translates to a sequence of keys, not just one
        # - my_field: Optional[list[OtherModel]] -> e.g. "myfield/0" for index 0
        #   parent_key = ["myfield",] ... ["myfield", "0"]
        #   parent_key_types = [list, OtherModel]
        parent_key: list[str] = []
        parent_key_types: list = []

        for i, key in enumerate(path_elements):
            is_final_key = i == len(path_elements) - 1
            # Add current key to parent key to enable nested type tracking
            parent_key.append(key)

            # Get next value
            next_value = None
            if isinstance(model, BaseModel):
                # Track parent and key for possible assignment later
                parent = model
                parent_key = [
                    key,
                ]
                parent_key_types = self._get_key_types(model.__class__, key)

                # If this is the final key, set the value
                if is_final_key:
                    return

                # Attempt to access the next attribute, handling None values
                next_value = getattr(model, key, None)

                # Handle missing values (initialize dict/list/model if necessary)
                if next_value is None:
                    next_type = parent_key_types[len(parent_key) - 1]
                    next_value = self._initialize_value(next_type)

            elif isinstance(model, list):
                # Handle lists
                try:
                    idx = int(key)
                except Exception as e:
                    raise IndexError(f"Invalid list index '{key}' at '{path}': {e}")

                # Get next type from parent key type information
                next_type = parent_key_types[len(parent_key) - 1]

                if len(model) > idx:
                    next_value = model[idx]
                else:
                    return

                if is_final_key:
                    return

            elif isinstance(model, dict):
                # Handle dictionaries (auto-create missing keys)

                # Get next type from parent key type information
                next_type = parent_key_types[len(parent_key) - 1]

                if is_final_key:
                    return

                if key not in model:
                    return
                else:
                    next_value = model[key]

            else:
                raise KeyError(f"Key '{key}' not found in model.")

            # Move deeper
            model = next_value

    def get_nested_value(self, path: str) -> Any:
        """Retrieve a nested value from the model using a '/'-separated path.

        Supports accessing nested attributes and list indices.

        Args:
            path (str): A '/'-separated path to the nested attribute (e.g., "key1/key2/0").

        Returns:
            Any: The retrieved value.

        Raises:
            KeyError: If a key is not found in the model.
            AttributeError: If the model declares the key, but EOS cannot read its value.
            IndexError: If a list index is out of bounds or invalid.

        Example:
            .. code-block:: python

                class Address(PydanticBaseModel):
                    city: str

                class User(PydanticBaseModel):
                    name: str
                    address: Address

                user = User(name="Alice", address=Address(city="New York"))
                city = user.get_nested_value("address/city")
                print(city)  # Output: "New York"

        """
        path_elements = path.strip("/").split("/")
        model: Any = self

        for key in path_elements:
            if isinstance(model, list):
                try:
                    model = model[int(key)]
                except (ValueError, IndexError) as e:
                    raise IndexError(f"Invalid list index at '{path}': {key}; {e}")
            elif isinstance(model, dict):
                try:
                    model = model[key]
                except Exception as e:
                    raise KeyError(f"Invalid dict key at '{path}': {key}; {e}")
            elif isinstance(model, BaseModel):
                try:
                    model = getattr(model, key)
                except AttributeError:
                    # A key that the model does not declare is a missing key. A declared key whose
                    # value EOS cannot read keeps the AttributeError.
                    if key in type(model).model_fields or hasattr(type(model), key):
                        raise
                    raise KeyError(f"Key '{key}' not found in model.") from None
            else:
                raise KeyError(f"Key '{key}' not found in model.")

        return model

    def set_nested_value(self, path: str, value: Any) -> None:
        """Set a nested value in the model using a '/'-separated path.

        Supports modifying nested attributes and list indices while preserving Pydantic validation.
        A member of a dictionary and an item of a list are validated with the whole field. An item
        of a list below another list or a dictionary is only checked for its type. A member or item
        that is a model cannot be set as a dictionary: set its fields or the whole field.
        Automatically initializes missing `Optional`, `Union`, `dict`, and `list` fields if necessary.
        If a missing field cannot be initialized, raises an exception.

        Triggers the callbacks registered by track_nested_value().

        Args:
            path (str): A '/'-separated path to the nested attribute (e.g., "key1/key2/0").
            value (Any): The new value to set.

        Raises:
            KeyError: If a key is not found in the model.
            IndexError: If a list index is out of bounds or invalid.
            ValueError: If a validation error occurs.
            TypeError: If a missing field cannot be initialized.

        Example:
            .. code-block:: python

                class Address(PydanticBaseModel):
                    city: Optional[str]

                class User(PydanticBaseModel):
                    name: str
                    address: Optional[Address]
                    settings: Optional[Dict[str, Any]]

                user = User(name="Alice", address=None, settings=None)
                user.set_nested_value("address/city", "Los Angeles")
                user.set_nested_value("settings/theme", "dark")

                print(user.address.city)  # Output: "Los Angeles"
                print(user.settings)  # Output: {'theme': 'dark'}

        """
        path = path.strip("/")
        # Store old value (if possible)
        try:
            old_value = self.get_nested_value(path)
        except Exception as e:
            # We can not get the old value
            # raise ValueError(f"Can not get old (current) value of '{path}': {e}") from e
            old_value = None

        # Proceed with core logic
        self._set_nested_value(path, value)

        self._report_tracked_value(path, old_value, value)

    def _tracked_paths(self) -> list[str]:
        """Return the paths with a callback, see `track_nested_value`."""
        return list(get_private_attr(self, "nested_value_callbacks", dict()))

    def _report_tracked_value(self, path: str, old_value: Any, value: Any) -> None:
        """Trigger the callbacks for a value that was set.

        Args:
            path (str): '/'-separated path of the value.
            old_value (Any): The value before.
            value (Any): The value now.
        """
        # Trigger all callbacks whose path is a prefix of set path
        triggered = set()
        nested_value_callbacks = get_private_attr(self, "nested_value_callbacks", dict())
        for cb_path, callbacks in nested_value_callbacks.items():
            # Match: cb_path == path, or cb_path is a prefix (parent) of path
            pass
            if path == cb_path or path.startswith(cb_path + "/"):
                for cb in callbacks:
                    # Prevent duplicate calls
                    if (cb_path, id(cb)) not in triggered:
                        cb(self, path, old_value, value)
                        triggered.add((cb_path, id(cb)))

    def _set_nested_value(self, path: str, value: Any) -> None:
        """Set a nested value core logic.

        Args:
            path (str): A '/'-separated path to the nested attribute (e.g., "key1/key2/0").
            value (Any): The new value to set.

        Raises:
            KeyError: If a key is not found in the model.
            IndexError: If a list index is out of bounds or invalid.
            ValueError: If a validation error occurs.
            TypeError: If a missing field cannot be initialized.
        """
        path_elements = path.strip("/").split("/")
        # The model we are currently working on
        model: Any = self
        # The model we get the type information from. It is a pydantic BaseModel
        parent: BaseModel = model
        # The field that provides type information for the current key
        # Fields may have nested types that translates to a sequence of keys, not just one
        # - my_field: Optional[list[OtherModel]] -> e.g. "myfield/0" for index 0
        #   parent_key = ["myfield",] ... ["myfield", "0"]
        #   parent_key_types = [list, OtherModel]
        parent_key: list[str] = []
        parent_key_types: list = []

        for i, key in enumerate(path_elements):
            is_final_key = i == len(path_elements) - 1
            # Add current key to parent key to enable nested type tracking
            parent_key.append(key)

            # Get next value
            next_value = None
            if isinstance(model, RootModel):
                # If this is the final key, set the value
                if is_final_key:
                    try:
                        getattr(model, "validate_and_set")(key, value)
                    except Exception as e:
                        raise ValueError(f"Error updating model: {e}") from e
                    return

                next_value = model.root

            elif isinstance(model, BaseModel):
                logger.debug(
                    f"Detected base model {model.__class__.__name__} of type {type(model)}"
                )
                # Track parent and key for possible assignment later
                parent = model
                parent_key = [
                    key,
                ]
                parent_key_types = self._get_key_types(model.__class__, key)

                # If this is the final key, set the value
                if is_final_key:
                    try:
                        model.__pydantic_validator__.validate_assignment(model, key, value)
                    except ValidationError as e:
                        raise ValueError(f"Error updating model: {e}") from e
                    return

                # Attempt to access the next attribute, handling None values
                next_value = getattr(model, key, None)

                # Handle missing values (initialize dict/list/model if necessary)
                if next_value is None:
                    next_type = parent_key_types[len(parent_key) - 1]
                    next_value = self._initialize_value(next_type)
                    if next_value is None:
                        raise TypeError(
                            f"Unable to initialize missing value for key '{key}' in path '{path}' with type {next_type} of {parent_key}:{parent_key_types}."
                        )
                    setattr(parent, key, next_value)
                    # pydantic may copy on validation assignment - reread to get the copied model
                    next_value = getattr(model, key, None)

            elif isinstance(model, list):
                logger.debug(f"Detected list of type {type(model)}")
                # Handle lists (ensure index exists and modify safely)
                try:
                    idx = int(key)
                except Exception as e:
                    raise IndexError(f"Invalid list index '{key}' at '{path}': {e}")

                # Get next type from parent key type information
                next_type = parent_key_types[len(parent_key) - 1]

                if is_final_key:
                    self._set_list_item(parent, parent_key, next_type, model, value, path)
                    return

                if len(model) > idx:
                    next_value = model[idx]
                else:
                    # Extend the list with default values if index is out of range
                    while len(model) <= idx:
                        next_value = self._initialize_value(next_type)
                        if next_value is None:
                            raise TypeError(
                                f"Unable to initialize missing value for key '{key}' in path '{path}' with type {next_type} of {parent_key}:{parent_key_types}."
                            )
                        model.append(next_value)

            elif isinstance(model, dict):
                logger.debug(f"Detected dict of type {type(model)}")
                # Handle dictionaries (auto-create missing keys)

                # Get next type from parent key type information
                next_type = parent_key_types[len(parent_key) - 1]

                if is_final_key:
                    # The field checks its members. Below a list they need the right type, and a
                    # model, e.g. a device, is set by its group or its fields.
                    is_model = isinstance(next_type, type) and issubclass(next_type, BaseModel)
                    if (is_model or list in parent_key_types[: len(parent_key) - 1]) and (
                        (isinstance(next_type, type) and not isinstance(value, next_type))
                        or (next_type is dict and not isinstance(value, dict))
                        or (next_type is list and not isinstance(value, list))
                    ):
                        raise TypeError(
                            f"Expected type {next_type} for key '{key}' in path '{path}', but got {type(value)}: {value}"
                        )
                    # Set the whole field: its validators check the member, too.
                    self._set_nested_value("/".join(path_elements[:-1]), {**model, key: value})
                    return

                if key not in model:
                    next_value = self._initialize_value(next_type)
                    if next_value is None:
                        raise TypeError(
                            f"Unable to initialize missing value for key '{key}' in path '{path}' with type {next_type} of {parent_key}:{parent_key_types}."
                        )
                    model[key] = next_value
                else:
                    next_value = model[key]

            else:
                raise KeyError(f"Key '{key}' not found in model.")

            # Move deeper
            model = next_value

    def _set_list_item(
        self,
        parent: BaseModel,
        parent_key: list[str],
        item_type: Any,
        current: list,
        value: Any,
        path: str,
    ) -> None:
        """Set an item of a list, and leave the list as it is if the item is not valid.

        An item of a list field has to pass the checks of the whole field. These can sort the list.
        It keeps its order here, so that the index stays the same.

        Args:
            parent (BaseModel): The model with the field that holds the list.
            parent_key (list[str]): The keys from the field to the item, the last one is its index.
            item_type (Any): The type of the item.
            current (list): The list. If it is too short, it is filled with default values.
            value (Any): The new value of the item.
            path (str): The path of the item, for error messages.

        Raises:
            ValueError: If the item or the list with it is not valid.
            TypeError: If a missing item cannot be initialized, or the item has the wrong type.
        """
        key = parent_key[-1]
        idx = int(key)
        items = list(current)
        while len(items) <= idx:
            missing = self._initialize_value(item_type)
            if missing is None:
                raise TypeError(
                    f"Unable to initialize missing value for key '{key}' in path '{path}' with type {item_type}."
                )
            items.append(missing)
        if item_type is float and type(value) is int:
            with contextlib.suppress(OverflowError):
                value = float(value)  # A JSON client can send 300.0 as 300
        if (
            (isinstance(item_type, type) and not isinstance(value, item_type))
            or (item_type is dict and not isinstance(value, dict))
            or (item_type is list and not isinstance(value, list))
        ):
            raise TypeError(
                f"Expected type {item_type} for key '{key}' in path '{path}', but got {type(value)}: {value}"
            )
        items[idx] = value
        is_model = isinstance(item_type, type) and issubclass(item_type, BaseModel)
        if len(parent_key) == 2 and not is_model:
            try:
                items[idx] = TypeAdapter(item_type).validate_python(value)
                parent.__pydantic_validator__.validate_assignment(
                    parent.model_copy(), parent_key[0], items
                )
            except ValidationError as e:
                raise ValueError(f"Error updating model: {e}") from e
        current[:] = items

    @staticmethod
    def _get_key_types(model: Type[BaseModel], key: str) -> List[Union[Type[Any], list, dict]]:
        """Returns a list of nested types for a given Pydantic model key.

        - Skips `Optional` and `Union`, using only the first non-None type.
        - Skips dictionary keys and only adds value types.
        - Keeps `list` and `dict` as origins.

        Args:
            model (Type[BaseModel]): The Pydantic model class to inspect.
            key (str): The attribute name in the model.

        Returns:
            List[Union[Type[Any], list, dict]]: A list of extracted types, preserving `list` and `dict` origins.

        Raises:
            TypeError: If the key does not exist or lacks a valid type annotation.
        """
        if not inspect.isclass(model):
            raise TypeError(f"Model '{model}' is not of class type.")

        if key not in model.model_fields:
            if key in model.model_computed_fields:
                raise TypeError(
                    f"Field '{key}' of model '{model.__name__}' is a read-only computed "
                    "field and cannot be updated."
                )
            raise TypeError(f"Field '{key}' does not exist in model '{model.__name__}'.")

        field_annotation = model.model_fields[key].annotation
        if not field_annotation:
            raise TypeError(
                f"Missing type annotation for field '{key}' in model '{model.__name__}'."
            )

        nested_types: list[Union[Type[Any], list, dict]] = []
        queue: list[Any] = [field_annotation]

        while queue:
            annotation = queue.pop(0)
            if isinstance(annotation, TypeVar):
                annotation = annotation.__bound__ or Any
            origin = get_origin(annotation)
            args = get_args(annotation)

            # Handle Union (Optional[X] is treated as Union[X, None])
            if origin is Union:
                queue.extend(arg for arg in args if arg is not type(None))
                continue

            # Handle lists and dictionaries
            if origin is list:
                nested_types.append(list)
                if args:
                    queue.append(args[0])  # Extract value type for list[T]
                continue

            if origin is dict:
                nested_types.append(dict)
                if len(args) == 2:
                    queue.append(args[1])  # Extract only the value type for dict[K, V]
                continue

            # If it's a BaseModel, add it to the list
            if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                nested_types.append(annotation)
                continue

            # Otherwise, it's a standard type (e.g., str, int, bool, float, etc.)
            nested_types.append(annotation)

        return nested_types

    @staticmethod
    def _initialize_value(type_hint: Type[Any] | None | list[Any] | dict[Any, Any]) -> Any:
        """Initialize a missing value based on the provided type hint.

        Args:
            type_hint (Type[Any] | None | list[Any] | dict[Any, Any]): The type hint that determines
                how the missing value should be initialized.

        Returns:
            Any: An instance of the expected type (e.g., list, dict, or Pydantic model), or `None`
                if initialization is not possible.

        Raises:
            TypeError: If instantiation fails.

        Example:
            - For `list[str]`, returns `[]`
            - For `dict[str, Any]`, returns `{}`
            - For `Address` (a Pydantic model), returns a new `Address()` instance.
        """
        if type_hint is None:
            return None

        # Handle direct instances of list or dict
        if isinstance(type_hint, list):
            return []
        if isinstance(type_hint, dict):
            return {}

        origin = get_origin(type_hint)

        # Handle generic list and dictionary
        if origin is list:
            return []
        if origin is dict:
            return {}

        # Handle Pydantic models
        if isinstance(type_hint, type) and issubclass(type_hint, BaseModel):
            try:
                return type_hint.model_construct()
            except Exception as e:
                raise TypeError(f"Failed to initialize model '{type_hint.__name__}': {e}")

        # Handle standard built-in types (int, float, str, bool, etc.)
        if isinstance(type_hint, type):
            try:
                return type_hint()
            except Exception as e:
                raise TypeError(f"Failed to initialize instance of '{type_hint.__name__}': {e}")

        raise TypeError(f"Unsupported type hint '{type_hint}' for initialization.")


class PydanticBaseModel(PydanticModelNestedValueMixin, BaseModel):
    """Base model with pendulum datetime support, nested value utilities, and stable hashing.

    This class provides:
    - ISO 8601 serialization/deserialization of `pendulum.DateTime` fields.
    - Nested attribute access and mutation via `PydanticModelNestedValueMixin`.
    - A consistent hash using a UUID for use in sets and as dictionary keys
    """

    # Enable custom serialization globally in config
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        use_enum_values=True,
        validate_assignment=True,
    )

    _uuid: str = PrivateAttr(default_factory=lambda: str(uuid.uuid4()))
    """str: A private UUID string generated on instantiation, used for hashing."""

    def __hash__(self) -> int:
        """Returns a stable hash based on the instance's UUID.

        Returns:
            int: Hash value derived from the model's UUID.
        """
        return hash(self._uuid)

    def reset_to_defaults(self) -> "PydanticBaseModel":
        """Resets the fields to their default values."""
        for field_name, field_info in self.__class__.model_fields.items():
            if field_info.default_factory is not None:  # Handle fields with default_factory
                default_value = field_info.get_default(call_default_factory=True)
            else:
                default_value = field_info.default
            try:
                setattr(self, field_name, default_value)
            except (AttributeError, TypeError, ValidationError):
                # Skip fields that are read-only or dynamically computed or can not be set to default
                pass
        return self

    # Override Pydantic’s serialization to include computed fields by default
    def model_dump(
        self, *args: Any, include_computed_fields: bool = True, **kwargs: Any
    ) -> dict[str, Any]:
        """Custom dump method to serialize computed fields by default."""
        kwargs.setdefault("exclude_computed_fields", not include_computed_fields)
        return super().model_dump(*args, **kwargs)

    def to_dict(self) -> dict:
        """Convert this pydantic model instance to a dictionary representation.

        Returns:
            dict: A dictionary where the keys are the field names of the PydanticBaseModel,
                and the values are the corresponding field values.
        """
        return self.model_dump()

    @classmethod
    def from_dict(cls, data: dict) -> Self:
        """Create a PydanticBaseModel instance from a dictionary.

        Args:
            data (dict): A dictionary containing data to initialize the PydanticBaseModel.
                        Keys should match the field names defined in the model.

        Returns:
            PydanticBaseModel: An instance of the PydanticBaseModel populated with the data.

        Notes:
            Works with derived classes by ensuring the `cls` argument is used to instantiate the object.
        """
        return cls.model_validate(data)

    def model_dump_json(self, *args: Any, indent: Optional[int] = None, **kwargs: Any) -> str:
        data = self.model_dump(*args, **kwargs)
        return json.dumps(data, indent=indent, default=str)

    def to_json(self) -> str:
        """Convert the PydanticBaseModel instance to a JSON string.

        Returns:
            str: The JSON representation of the instance.
        """
        return self.model_dump_json()

    @classmethod
    def from_json(cls, json_str: str) -> Self:
        """Create an instance of the PydanticBaseModel class or its subclass from a JSON string.

        Args:
            json_str (str): JSON string to parse and convert into a PydanticBaseModel instance.

        Returns:
            PydanticBaseModel: A new instance of the class, populated with data from the JSON string.

        Notes:
            Works with derived classes by ensuring the `cls` argument is used to instantiate the object.
        """
        data = json.loads(json_str)
        return cls.model_validate(data)

    @classmethod
    def _field_extra_dict(
        cls,
        model_field: Union[FieldInfo, ComputedFieldInfo],
    ) -> Dict[str, Any]:
        """Return the ``json_schema_extra`` dictionary for a given model field.

        This method provides a safe and unified way to access the
        ``json_schema_extra`` metadata associated with a Pydantic field
        definition. It supports both standard fields defined via
        ``Field(...)`` and computed fields, and gracefully handles
        cases where ``json_schema_extra`` is not present.

        Args:
            model_field (Union[FieldInfo, ComputedFieldInfo]):
                The Pydantic field object from which to extract
                ``json_schema_extra`` metadata. This can be obtained
                from ``model.model_fields[field_name]`` or
                ``model.model_computed_fields[field_name]``.

        Returns:
            Dict[str, Any]:
                A dictionary containing the field’s ``json_schema_extra``
                metadata. If no metadata is available, an empty dictionary
                is returned.

        Raises:
            None:
                This method does not raise. Missing metadata is handled
                gracefully by returning an empty dictionary.

        Examples:
            .. code-block:: python

                class User(Base):
                    name: str = Field(
                        json_schema_extra={"description": "User name"}
                )

                field = User.model_fields["name"]
                User.get_field_extra_dict(field)
                {'description': 'User name'}

                missing = User.model_fields.get("unknown", None)
                User.get_field_extra_dict(missing) if missing else {}
                {}

        """
        if model_field is None:
            return {}

        # Pydantic v2 primary location
        extra = getattr(model_field, "json_schema_extra", None)
        if isinstance(extra, dict):
            return extra

        # Pydantic v1 compatibility fallback
        fi = getattr(model_field, "field_info", None)
        if fi is not None:
            extra = getattr(fi, "json_schema_extra", None)
            if isinstance(extra, dict):
                return extra

        return {}

    @classmethod
    def field_description(cls, field_name: str) -> Optional[str]:
        """Return a human-readable description for a model field.

        Looks up descriptions for both regular and computed fields.
        Resolution order:

        Normal fields:
            1) json_schema_extra["description"]
            2) field.description

        Computed fields:
            1) ComputedFieldInfo.description
            2) function docstring (func.__doc__)
            3) json_schema_extra["description"]

        If a field exists but no description is found, returns "-".
        If the field does not exist, returns None.

        Args:
            field_name: Field name.

        Returns:
            Description string, "-" if missing, or None if not a field.
        """
        # 1) Regular declared fields
        field: FieldInfo | None = cls.model_fields.get(field_name)
        if field is not None:
            extra = cls._field_extra_dict(field)
            if "description" in extra:
                return str(extra["description"])
            # some FieldInfo may also have .description directly
            if getattr(field, "description", None):
                return str(field.description)

            return None

        # 2) Computed fields live in a separate mapping
        cfield: ComputedFieldInfo | None = cls.model_computed_fields.get(field_name)
        if cfield is None:
            return None

        # 2a) ComputedFieldInfo may have a description attribute
        if getattr(cfield, "description", None):
            return str(cfield.description)

        # 2b) fallback to wrapped property's docstring
        func = getattr(cfield, "func", None)
        if func and func.__doc__:
            return func.__doc__.strip()

        # 2c) last resort: json_schema_extra if you use it for computed fields
        extra = cls._field_extra_dict(cfield)
        if "description" in extra:
            return str(extra["description"])

        return "-"

    @classmethod
    def field_deprecated(cls, field_name: str) -> Optional[str]:
        """Return the deprecated metadata of a model field, if available.

        This method retrieves the `Field` specification from the model's
        `model_fields` registry and extracts its description from the field's
        `json_schema_extra` / `extra` metadata (as provided by
        `_field_extra_dict`). If the field does not exist or no description is
        present, ``None`` is returned.

        Args:
            field_name (str):
                Name of the field whose deprecated info should be returned.

        Returns:
            Optional[str]:
                The textual deprecated info if present, otherwise ``None``.
        """
        field = cls.model_fields.get(field_name)
        if not field:
            return None
        extra = cls._field_extra_dict(field)
        if "deprecated" in extra:
            return str(extra["deprecated"])
        return None

    @classmethod
    def field_examples(cls, field_name: str) -> Optional[list[Any]]:
        """Return the examples metadata of a model field, if available.

        This method retrieves the `Field` specification from the model's
        `model_fields` registry and extracts its description from the field's
        `json_schema_extra` / `extra` metadata (as provided by
        `_field_extra_dict`). If the field does not exist or no description is
        present, ``None`` is returned.

        Args:
            field_name (str):
                Name of the field whose examples should be returned.

        Returns:
            Optional[list[Any]]:
                The examples if present, otherwise ``None``.
        """
        field = cls.model_fields.get(field_name)
        if not field:
            return None
        extra = cls._field_extra_dict(field)
        if "examples" in extra:
            return extra["examples"]
        return None


DateTimeDataInput = dict[str, str | list[float | int | str | None]]
DateTimeDataValues = dict[str, str | DateTime | Duration | list[float | int | str | None]]


class PydanticDateTimeData(RootModel):
    """Pydantic model for time series data with consistent value lengths.

    This model validates a dictionary where:
    - Keys are strings representing data series names
    - Values are lists of numeric or string values
    - Special keys 'start_datetime' and 'interval' can contain string values
    for time series indexing
    - All value lists must have the same length

    Example:
        .. code-block:: python

            {
                "start_datetime": "2024-01-01 00:00:00",  # optional
                "interval": "1 hour",                     # optional
                "loadforecast_power_w": [20.5, 21.0, 22.1],
                "load_min": [18.5, 19.0, 20.1]
            }

    """

    # The wire format contains strings; validate_root normalizes the two
    # indexing values to Pendulum objects. Keep the existing input schema.
    root: Annotated[
        DateTimeDataValues,
        GetPydanticSchema(lambda source_type, handler: handler(DateTimeDataInput)),
    ]

    @field_validator("root", mode="after")
    @classmethod
    def validate_root(cls, value: dict[str, Any]) -> DateTimeDataValues:
        # Validate that all keys are strings
        if not all(isinstance(k, str) for k in value.keys()):
            raise ValueError("All keys in the dictionary must be strings.")

        # A list with only None must not cost the values of the other lists.
        lists = [v for v in value.values() if isinstance(v, list)]
        if lists and all(item is None for v in lists for item in v):
            raise ValueError("Lists cannot contain only None values.")

        # Validate that all lists have consistent lengths (if they are lists)
        list_lengths = [len(v) for v in lists]
        if len(set(list_lengths)) > 1:
            raise ValueError("All lists in the dictionary must have the same length.")

        # Validate special keys
        if "start_datetime" in value.keys():
            value["start_datetime"] = to_datetime(
                value["start_datetime"], in_timezone=naive_input_timezone.get()
            )
        if "interval" in value.keys():
            value["interval"] = to_duration(value["interval"])

        return value

    def to_dict(self) -> DateTimeDataValues:
        """Convert the model to a plain dictionary.

        Returns:
            Dict containing the validated data.
        """
        return self.root

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PydanticDateTimeData":
        """Create a PydanticDateTimeData instance from a dictionary.

        Args:
            data: Input dictionary

        Returns:
            PydanticDateTimeData instance
        """
        return cls(root=data)


def _datetime_index_key(index: Any, tz: Optional[str]) -> str:
    """Render a datetime index key of the datetime models.

    The key names the same instant in every host timezone; its offset is the one of ``tz``, or
    UTC without one, never the host's (#1592). A naive ``index`` is read as ``to_datetime``
    reads it.

    Args:
        index: A datetime-like value.
        tz: Timezone name of the model, or None.

    Returns:
        str: The ISO 8601 datetime string of ``index`` in ``tz``, in UTC without one.
    """
    return to_datetime(index, as_string=True, in_timezone=tz or "UTC")


def _datetime_index_keys(index: pd.Index, tz: Optional[str]) -> list[str]:
    """Render all keys of an index, each as `_datetime_index_key` does.

    A timezone-aware datetime index is converted at once, which is several times faster than one
    value after the other.

    Args:
        index: An index with datetime-like values.
        tz: Timezone name of the model, or None.

    Returns:
        list[str]: The ISO 8601 datetime strings of ``index`` in ``tz``, in UTC without one.
    """
    if (
        not isinstance(index, pd.DatetimeIndex)
        or index.tz is None
        or len(index) == 0
        or index.hasnans
    ):
        return [_datetime_index_key(value, tz) for value in index]
    timezone = to_datetime(index[0], in_timezone=tz or "UTC").timezone
    keys = [value.isoformat() for value in index.tz_convert(timezone).to_pydatetime()]
    if timezone is not None and timezone.name == "UTC":
        return [key.removesuffix("+00:00") + "Z" for key in keys]
    return keys


# Timezone of naive times in validated input, None for the one of the host. The REST interface sets
# the one of the location for a request, see the endpoints that receive these models.
naive_input_timezone: ContextVar[Optional[str]] = ContextVar("naive_input_timezone", default=None)


def _input_datetime_index_key(index: Any, tz: Optional[str]) -> str:
    """Render a datetime index key of validated input or of a row access in ``tz``.

    A naive ``index`` is a local time in ``naive_input_timezone``, by default of the host,
    whatever ``tz`` is. So the same input always is the same row.
    """
    return _datetime_index_key(to_datetime(index, in_timezone=naive_input_timezone.get()), tz)


def _render_index_in_tz(data: Dict[str, Any], tz: Optional[str]) -> None:
    """Render the keys of a datetime model's ``data`` in ``tz``, in place.

    In place, as assigning ``data`` would validate the model again.

    Args:
        data: Mapping of datetime index keys to row or series values.
        tz: Timezone name of the model, or None.
    """
    rendered = {_datetime_index_key(key, tz): value for key, value in data.items()}
    data.clear()
    data.update(rendered)


def _pandas_timezone_name(sample: pd.Timestamp) -> str:
    """Name the timezone of timezone-aware pandas data for ``tz`` of the datetime models.

    `to_timezone` names the timezone, or the ``Etc/GMT`` zone of a fixed offset such as pandas'
    ``UTC+02:00``. An offset without such a zone (e.g. +05:30) gets ``UTC``; the keys name the
    same instants either way.

    Args:
        sample: A timezone-aware timestamp of the data.

    Returns:
        str: A timezone name accepted by ``tz``.
    """
    try:
        return to_timezone(date_time=sample, as_string=True)
    except ValueError:
        return "UTC"


def _index_timezone_name(index: pd.Index) -> Optional[str]:
    """Name the timezone of a timezone-aware datetime index, None for any other index."""
    if not isinstance(index, pd.DatetimeIndex) or index.tz is None or len(index) == 0:
        return None
    return _pandas_timezone_name(index[0])


class PydanticDateTimeDataFrame(PydanticBaseModel):
    """Pydantic model for validating pandas DataFrame data with datetime index."""

    data: Dict[str, Dict[str, Any]]
    dtypes: Dict[str, str] = Field(default_factory=dict)
    tz: Optional[str] = Field(
        default=None, json_schema_extra={"description": "Timezone for datetime values"}
    )
    datetime_columns: list[str] = Field(
        default_factory=lambda: ["date_time"],
        json_schema_extra={"description": "Columns to be treated as datetime"},
    )

    @field_validator("tz")
    @classmethod
    def validate_timezone(cls, v: Optional[str]) -> Optional[str]:
        """Validate that the timezone is valid."""
        if v is not None:
            try:
                ZoneInfo(v)
            except KeyError:
                raise ValueError(f"Invalid timezone: {v}")
        return v

    @field_validator("data", mode="before")
    @classmethod
    def validate_data(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        if not v:
            return v

        # Validate consistent columns
        try:
            columns = set(next(iter(v.values())).keys())
        except AttributeError:
            raise ValueError(
                "Data values must be dicts (DataFrame format), not scalars. Use DateTimeData or DateTimeSeries format instead."
            )
        if not all(set(row.keys()) == columns for row in v.values()):
            raise ValueError("All rows must have the same columns")

        # Convert index datetime strings; `render_index_in_tz` renders them in `tz` afterwards,
        # as `tz` is validated after `data`.
        try:
            d = {_input_datetime_index_key(dt, None): value for dt, value in v.items()}
            v = d
        except (ValueError, TypeError) as e:
            raise ValueError(f"Invalid datetime string in index: {e}")

        return v

    @model_validator(mode="after")
    def render_index_in_tz(self) -> "PydanticDateTimeDataFrame":
        """Render the index keys in ``tz``, once all fields are validated."""
        _render_index_in_tz(self.data, self.tz)
        return self

    @model_validator(mode="after")
    def convert_datetime_columns(self) -> "PydanticDateTimeDataFrame":
        """Convert the values of ``datetime_columns``, once all fields are validated.

        A missing value becomes None, also the NaT of pandas: in JSON it would be the text "NaT",
        which cannot be read again.
        """
        in_timezone = self.tz or naive_input_timezone.get()
        try:
            for row in self.data.values():
                for column in row.keys() & self.datetime_columns:
                    if pd.isna(row[column]):
                        row[column] = None
                    else:
                        row[column] = to_datetime(row[column], in_timezone=in_timezone)
        except (ValueError, TypeError) as e:
            raise ValueError(f"Invalid datetime value in column: {e}")
        return self

    @field_validator("dtypes")
    @classmethod
    def validate_dtypes(cls, v: Dict[str, str], info: ValidationInfo) -> Dict[str, str]:
        if not v:
            return v

        # Allowed exact dtypes
        valid_base_dtypes = {"int64", "float64", "bool", "object", "string", "str"}

        def is_valid_dtype(dtype: str) -> bool:
            # Allow timezone-aware or naive datetime64 - pandas 3.0 also has us
            if dtype.startswith("datetime64[ns") or dtype.startswith("datetime64[us"):
                return True
            return dtype in valid_base_dtypes

        invalid_dtypes = [dtype for dtype in v.values() if not is_valid_dtype(dtype)]
        if invalid_dtypes:
            raise ValueError(f"Unsupported dtypes: {set(invalid_dtypes)}")

        # Cross-check with data column existence
        data = info.data.get("data", {})
        if data:
            columns = set(next(iter(data.values())).keys())
            missing_columns = set(v.keys()) - columns
            if missing_columns:
                raise ValueError(f"dtype columns must exist in data columns: {missing_columns}")

        return v

    def to_dataframe(self) -> pd.DataFrame:
        """Convert the validated model data to a pandas DataFrame."""
        df = pd.DataFrame.from_dict(self.data, orient="index")

        # Convert index to datetime
        # index = pd.Index([to_datetime(dt, in_timezone=self.tz) for dt in df.index])
        index = [to_datetime(dt, in_timezone=self.tz) for dt in df.index]
        df.index = index

        # Check if 'date_time' column exists, if not, create it
        if "date_time" not in df.columns:
            df["date_time"] = df.index

        dtype_mapping = {
            "int": int,
            "float": float,
            "str": str,
            "bool": bool,
        }

        # Apply dtypes
        for col, dtype in self.dtypes.items():
            if dtype.startswith("datetime64[ns") or dtype.startswith("datetime64[us"):
                df[col] = pd.to_datetime(df[col], utc=True)
            elif dtype in dtype_mapping.keys():
                df[col] = df[col].astype(dtype_mapping[dtype])
            else:
                pass

        return df

    @classmethod
    def _detect_data_tz(cls, df: pd.DataFrame) -> Optional[str]:
        """Detect timezone of pandas data."""
        # Index first (strongest signal)
        index_tz = _index_timezone_name(df.index)
        if index_tz is not None:
            return index_tz

        # Then datetime columns
        for col in df.columns:
            if is_datetime64_any_dtype(df[col]):
                values = df[col].dropna()
                if getattr(df[col].dt, "tz", None) is not None and len(values) > 0:
                    return _pandas_timezone_name(values.iloc[0])

        return None

    @classmethod
    def from_dataframe(
        cls, df: pd.DataFrame, tz: Optional[str] = None
    ) -> "PydanticDateTimeDataFrame":
        """Create a PydanticDateTimeDataFrame instance from a pandas DataFrame."""
        # resolve timezone
        data_tz = cls._detect_data_tz(df)

        if tz is not None:
            resolved_tz = tz
            if data_tz and data_tz != tz:
                warning_msg = (
                    f"Forcing Pydantic dataframe timezone to '{resolved_tz}' - "
                    f"data timezone was '{data_tz}'."
                )
                logger.warning(warning_msg)
        else:
            if data_tz:
                resolved_tz = data_tz
            else:
                # Use local timezone
                resolved_tz = to_timezone(as_string=True)

        # normalize index
        index = pd.Index(
            [to_datetime(dt, as_string=True, in_timezone=resolved_tz) for dt in df.index]
        )
        df.index = index

        # normalize datetime columns
        datetime_columns = [col for col in df.columns if is_datetime64_any_dtype(df[col])]
        for col in datetime_columns:
            if df[col].dt.tz is None:
                df[col] = df[col].dt.tz_localize(resolved_tz)
            else:
                df[col] = df[col].dt.tz_convert(resolved_tz)

        return cls(
            data=cast(dict[str, dict[str, Any]], df.to_dict(orient="index")),
            dtypes=cast(dict[str, str], {col: str(dtype) for col, dtype in df.dtypes.items()}),
            tz=resolved_tz,
            datetime_columns=datetime_columns,
        )

    # --- Direct Manipulation Methods ---

    def _normalize_index(self, index: str | DateTime) -> str:
        """Normalize index into timezone-aware datetime string.

        Args:
            index (str | DateTime): A datetime-like value.

        Returns:
            str: Normalized datetime string based on model timezone.
        """
        return _input_datetime_index_key(index, self.tz)

    def add_row(self, index: str | DateTime, row: Dict[str, Any]) -> None:
        """Add a new row to the dataset.

        Args:
            index (str | DateTime): Timestamp of the new row.
            row (Dict[str, Any]): Dictionary of column values. Must match existing columns.

        Raises:
            ValueError: If row does not contain the exact same columns as existing rows.
        """
        idx = self._normalize_index(index)

        if self.data:
            existing_cols = set(next(iter(self.data.values())).keys())
            if set(row.keys()) != existing_cols:
                raise ValueError(f"Row must have exactly these columns: {existing_cols}")
        self.data[idx] = row

    def update_row(self, index: str | DateTime, updates: Dict[str, Any]) -> None:
        """Update values for an existing row.

        Args:
            index (str | DateTime): Timestamp of the row to modify.
            updates (Dict[str, Any]): Key/value pairs of columns to update.

        Raises:
            KeyError: If row or column does not exist.
        """
        idx = self._normalize_index(index)
        if idx not in self.data:
            raise KeyError(f"Row {idx} not found")
        for col, value in updates.items():
            if col not in self.data[idx]:
                raise KeyError(f"Column {col} does not exist")
            self.data[idx][col] = value

    def delete_row(self, index: str | DateTime) -> None:
        """Delete a row from the dataset.

        Args:
            index (str | DateTime): Timestamp of the row to delete.
        """
        idx = self._normalize_index(index)
        if idx in self.data:
            del self.data[idx]

    def set_value(self, index: str | DateTime, column: str, value: Any) -> None:
        """Set a single cell value.

        Args:
            index (str | datetime): Timestamp of the row.
            column (str): Column name.
            value (Any): New value.
        """
        self.update_row(index, {column: value})

    def get_value(self, index: str | DateTime, column: str) -> Any:
        """Retrieve a single cell value.

        Args:
            index (str | DateTime): Timestamp of the row.
            column (str): Column name.

        Returns:
            Any: Value stored at the given location.
        """
        idx = self._normalize_index(index)
        return self.data[idx][column]

    def add_column(self, name: str, default: Any = None, dtype: Optional[str] = None) -> None:
        """Add a new column to all rows.

        Args:
            name (str): Name of the column to add.
            default (Any, optional): Default value for all rows. Defaults to None.
            dtype (Optional[str], optional): Declared data type. Defaults to None.
        """
        for row in self.data.values():
            row[name] = default
        if dtype:
            self.dtypes[name] = dtype

    def rename_column(self, old: str, new: str) -> None:
        """Rename a column across all rows.

        Args:
            old (str): Existing column name.
            new (str): New column name.

        Raises:
            KeyError: If column does not exist.
        """
        for row in self.data.values():
            if old not in row:
                raise KeyError(f"Column {old} does not exist")
            row[new] = row.pop(old)
        if old in self.dtypes:
            self.dtypes[new] = self.dtypes.pop(old)
        if old in self.datetime_columns:
            self.datetime_columns = [new if c == old else c for c in self.datetime_columns]

    def drop_column(self, name: str) -> None:
        """Remove a column from all rows.

        Args:
            name (str): Column to remove.
        """
        for row in self.data.values():
            if name in row:
                del row[name]
        self.dtypes.pop(name, None)
        self.datetime_columns = [c for c in self.datetime_columns if c != name]


class PydanticDateTimeSeries(PydanticBaseModel):
    """Pydantic model for validating pandas Series with datetime index in JSON format.

    This model handles Series data serialized with orient='index', where the keys are
    datetime strings and values are the series values. Provides validation and
    conversion between JSON and pandas Series with datetime index.

    Attributes:
        data (Dict[str, Any]): Dictionary mapping datetime strings to values.
        dtype (str): The data type of the series values.
        tz (str | None): Timezone name if the datetime index is timezone-aware.
    """

    data: Dict[str, Any]
    dtype: str = Field(default="float64")
    tz: Optional[str] = Field(default=None)

    @field_validator("data", mode="after")
    @classmethod
    def validate_datetime_index(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        """Validate that all keys can be parsed as datetime strings.

        The keys are rendered in UTC here; `render_index_in_tz` renders them in ``tz``
        afterwards, as ``tz`` is validated after ``data``.

        Args:
            v: Dictionary with datetime string keys and series values.

        Returns:
            The validated data dictionary.

        Raises:
            ValueError: If any key cannot be parsed as a datetime.
        """
        try:
            return {_input_datetime_index_key(dt_str, None): value for dt_str, value in v.items()}
        except (ValueError, TypeError) as e:
            raise ValueError(f"Invalid datetime string in index: {e}")

    @field_validator("tz")
    def validate_timezone(cls, v: Optional[str]) -> Optional[str]:
        """Validate that the timezone is valid."""
        if v is not None:
            try:
                ZoneInfo(v)
            except KeyError:
                raise ValueError(f"Invalid timezone: {v}")
        return v

    @model_validator(mode="after")
    def render_index_in_tz(self) -> "PydanticDateTimeSeries":
        """Render the index keys in ``tz``, once all fields are validated."""
        _render_index_in_tz(self.data, self.tz)
        return self

    def to_series(self) -> pd.Series:
        """Convert the validated model data to a pandas Series.

        Returns:
            A pandas Series with datetime index constructed from the model data.
        """
        index = [to_datetime(dt, in_timezone=self.tz) for dt in list(self.data.keys())]

        series = pd.Series(data=list(self.data.values()), index=index, dtype=self.dtype)
        return series

    @classmethod
    def from_series(cls, series: pd.Series, tz: Optional[str] = None) -> "PydanticDateTimeSeries":
        """Create a PydanticDateTimeSeries instance from a pandas Series.

        Args:
            series: The pandas Series with datetime index to convert.
            tz: Timezone to render the index in. Defaults to the timezone of a timezone-aware
                index, else (naive index) the host-local timezone.

        Returns:
            A new instance containing the Series data.

        Raises:
            ValueError: If series index is not datetime type.

        Example:
        .. code-block:: python

            dates = pd.date_range('2024-01-01', periods=3)
            s = pd.Series([1.1, 2.2, 3.3], index=dates)
            model = PydanticDateTimeSeries.from_series(s)

        """
        if tz is None and len(series.index) > 0:
            tz = _index_timezone_name(series.index) or to_timezone(as_string=True)

        series.index = pd.Index(_datetime_index_keys(series.index, tz))

        # The keys are already rendered in ``tz``. Validating them would parse and render each one
        # twice more, which takes most of the time of a long series (#1833).
        model = cls(data={}, dtype=str(series.dtype), tz=tz)
        model.data.update(cast(dict[str, Any], series.to_dict()))
        return model


def set_private_attr(
    model: Union[PydanticBaseModel, PydanticModelNestedValueMixin], key: str, value: Any
) -> None:
    """Set a private attribute for a model instance (not stored in model itself)."""
    if model not in _model_private_state:
        _model_private_state[model] = {}
    _model_private_state[model][key] = value


def get_private_attr(
    model: Union[PydanticBaseModel, PydanticModelNestedValueMixin], key: str, default: Any = None
) -> Any:
    """Get a private attribute or return default."""
    return _model_private_state.get(model, {}).get(key, default)


def del_private_attr(
    model: Union[PydanticBaseModel, PydanticModelNestedValueMixin], key: str
) -> None:
    """Delete a private attribute."""
    if model in _model_private_state and key in _model_private_state[model]:
        del _model_private_state[model][key]
