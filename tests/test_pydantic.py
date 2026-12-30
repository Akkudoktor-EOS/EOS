from typing import Any, Optional, Union
from unittest.mock import Mock

import pandas as pd
import pendulum
import pytest
from pydantic import BaseModel, Field, ValidationError, computed_field, model_validator

from akkudoktoreos.core.pydantic import (
    PydanticBaseModel,
    PydanticDateTimeData,
    PydanticDateTimeDataFrame,
    PydanticDateTimeSeries,
    PydanticModelNestedValueMixin,
    merge_models,
)
from akkudoktoreos.utils.datetimeutil import DateTime, compare_datetimes, to_datetime

# Host timezones the index rendering must not depend on (#1592).
HOST_TIMEZONES = ["UTC", "Europe/Berlin", "America/New_York"]
# 08:00 UTC: 10:00 in Berlin (summer time), 17:00 in Tokyo.
UTC_START = "2026-09-16T08:00:00+00:00"
# The same instant with a fixed offset, as pandas reads it from a string.
OFFSET_START = "2026-09-16T05:00:00-03:00"


class PydanticTestModel(PydanticBaseModel):
    """Minimal test model for exercising PydanticBaseModel helpers."""

    datetime_field: DateTime = Field(
        ...,
        description="A datetime field with pendulum support.",
        json_schema_extra={"description": "A datetime field with pendulum support."},
    )

    optional_field: Optional[str] = Field(
        default=None,
        # optional field with no description
    )

    # ---------------------------------------------------------------------
    # Additional fields to support metadata-based testing
    # ---------------------------------------------------------------------

    described_field: str = Field(
        default="x",
        description="A described string",
        json_schema_extra={"description": "A described string"},
    )

    deprecated_field: str = Field(
        default="y",
        description="A deprecated string field",
        json_schema_extra={"deprecated": "Use new_field instead"},
    )

    example_field: str = Field(
        default="z",
        description="An example-backed string field",
        json_schema_extra={"examples": ["a", "b", "c"]},
    )


class Address(PydanticBaseModel):
    city: Optional[str] = None
    postal_code: Optional[str] = None


class User(PydanticBaseModel):
    name: str
    addresses: Optional[list[Address]] = None
    settings: Optional[dict[str, str]] = None


class Page(PydanticBaseModel):
    """A model with a field that needs a value."""

    lines: list[str]


class Book(PydanticBaseModel):
    """A model with a computed field that reads a field which needs a value."""

    title: str
    pages: Page

    @computed_field  # type: ignore[prop-decorator]
    @property
    def first_line(self) -> str:
        return self.pages.lines[0]


class Library(PydanticBaseModel):
    """A model with an optional list of other models."""

    books: Optional[list[Book]] = None


class SampleNestedModel(PydanticBaseModel):
    threshold: int
    enabled: bool = True


class SampleModel(PydanticBaseModel):
    name: str
    count: int
    config: SampleNestedModel
    optional: str | None = None


class TestMergeModels:
    """Test suite for the merge_models utility function with None overriding."""

    def test_flat_override(self):
        """Top-level fields in update_dict override those in source, including None."""
        source = SampleModel.model_validate(dict(name="Test", count=10, config={"threshold": 5}))
        update = {"name": "Updated"}
        result = merge_models(source, update)

        assert result["name"] == "Updated"
        assert result["count"] == 10
        assert result["config"]["threshold"] == 5

    def test_flat_override_with_none(self):
        """Update with None value should override source value."""
        source = SampleModel.model_validate(dict(name="Test", count=10, config={"threshold": 5}, optional="keep me"))
        update = {"optional": None}
        result = merge_models(source, update)

        assert result["optional"] is None

    def test_nested_override(self):
        """Nested fields in update_dict override nested fields in source, including None."""
        source = SampleModel.model_validate(dict(name="Test", count=10, config={"threshold": 5, "enabled": True}))
        update = {"config": {"threshold": 99, "enabled": False}}
        result = merge_models(source, update)

        assert result["config"]["threshold"] == 99
        assert result["config"]["enabled"] is False

    def test_nested_override_with_none(self):
        """Nested update with None should override nested source values."""
        source = SampleModel.model_validate(dict(name="Test", count=10, config={"threshold": 5, "enabled": True}))
        update = {"config": {"threshold": None}}
        result = merge_models(source, update)

        assert result["config"]["threshold"] is None
        assert result["config"]["enabled"] is True  # untouched because not in update

    def test_preserve_source_values(self):
        """Source values are preserved if not overridden in update_dict."""
        source = SampleModel.model_validate(dict(name="Source", count=7, config={"threshold": 1}))
        update: dict[str, Any] = {}
        result = merge_models(source, update)

        assert result["name"] == "Source"
        assert result["count"] == 7
        assert result["config"]["threshold"] == 1

    def test_update_extends_source(self):
        """Optional fields in update_dict are added to result."""
        source = SampleModel.model_validate(dict(name="Test", count=10, config={"threshold": 5}))
        update = {"optional": "new value"}
        result = merge_models(source, update)

        assert result["optional"] == "new value"

    def test_update_extends_source_with_none(self):
        """Optional field with None in update_dict is added and overrides source."""
        source = SampleModel.model_validate(dict(name="Test", count=10, config={"threshold": 5}, optional="value"))
        update = {"optional": None}
        result = merge_models(source, update)

        assert result["optional"] is None

    def test_deep_merge_behavior(self):
        """Nested updates merge with source, overriding only specified subkeys."""
        source = SampleModel.model_validate(dict(name="Model", count=3, config={"threshold": 1, "enabled": False}))
        update = {"config": {"enabled": True}}
        result = merge_models(source, update)

        assert result["config"]["enabled"] is True
        assert result["config"]["threshold"] == 1

    def test_override_all(self):
        """All fields in update_dict override all fields in source, including None."""
        source = SampleModel.model_validate(dict(name="Orig", count=1, config={"threshold": 10, "enabled": True}))
        update = {
            "name": "New",
            "count": None,
            "config": {"threshold": 50, "enabled": None}
        }
        result = merge_models(source, update)

        assert result["name"] == "New"
        assert result["count"] is None
        assert result["config"]["threshold"] == 50
        assert result["config"]["enabled"] is None


class TestPydanticModelNestedValueMixin:
    """Umbrella test class to group all test cases for `PydanticModelNestedValueMixin`."""

    @pytest.fixture
    def user_instance(self):
        """Fixture to initialize a sample User instance."""
        return User(name="Alice", addresses=None, settings=None)

    def test_get_key_types_for_simple_field(self):
        """Test _get_key_types for a simple string field."""
        key_types = PydanticModelNestedValueMixin._get_key_types(User, "name")
        assert key_types == [str], f"Expected [str], got {key_types}"

    def test_get_key_types_for_list_of_models(self):
        """Test _get_key_types for a list of Address models."""
        key_types = PydanticModelNestedValueMixin._get_key_types(User, "addresses")
        assert key_types == [list, Address], f"Expected [list, Address], got {key_types}"

    def test_get_key_types_for_dict_field(self):
        """Test _get_key_types for a dictionary field."""
        key_types = PydanticModelNestedValueMixin._get_key_types(User, "settings")
        assert key_types == [dict, str], f"Expected [dict, str], got {key_types}"

    def test_get_key_types_for_optional_field(self):
        """Test _get_key_types correctly handles Optional fields."""
        key_types = PydanticModelNestedValueMixin._get_key_types(Address, "city")
        assert key_types == [str], f"Expected [str], got {key_types}"

    def test_get_key_types_for_non_existent_field(self):
        """Test _get_key_types raises an error for non-existent field."""
        with pytest.raises(TypeError):
            PydanticModelNestedValueMixin._get_key_types(User, "unknown_field")

    def test_get_key_types_for_computed_field(self):
        """Test _get_key_types reports a computed field as read-only."""

        class WithComputed(BaseModel):
            value: int = 1

            @computed_field  # type: ignore[prop-decorator]
            @property
            def doubled(self) -> int:
                return self.value * 2

        with pytest.raises(TypeError, match="read-only computed field"):
            PydanticModelNestedValueMixin._get_key_types(WithComputed, "doubled")

    def test_get_key_types_for_instance_raises(self, user_instance):
        """Test _get_key_types raises an error for an instance."""
        with pytest.raises(TypeError):
            PydanticModelNestedValueMixin._get_key_types(user_instance, "unknown_field")

    @pytest.fixture
    def library(self) -> Library:
        """Fixture to initialize a library whose first book got a title, but no pages."""
        library = Library()
        library.set_nested_value("books/0/title", "B")
        return library

    @pytest.mark.parametrize("path", ["no_such_key", "books/0/no_such_key"])
    def test_get_nested_value_of_a_missing_key_raises_key_error(
        self, library: Library, path: str
    ) -> None:
        """A key that the model does not have raises KeyError, also below a model of a list."""
        with pytest.raises(KeyError, match="no_such_key"):
            library.get_nested_value(path)

    def test_get_nested_value_of_a_field_without_a_value_raises_attribute_error(
        self, library: Library
    ) -> None:
        """A field of the model that has no value raises AttributeError, as the path exists."""
        with pytest.raises(AttributeError, match="pages"):
            library.get_nested_value("books/0/pages")

    def test_get_nested_value_of_a_computed_field(self, library: Library) -> None:
        """A computed field gives its value, and raises AttributeError when its code fails."""
        book = Book(title="C", pages=Page(lines=["first"]))

        assert book.get_nested_value("first_line") == "first"

        with pytest.raises(AttributeError, match="pages"):
            library.get_nested_value("books/0/first_line")

    def test_set_nested_value_in_model(self, user_instance):
        """Test setting nested value in a model field (Address -> city)."""
        assert user_instance.addresses is None

        user_instance.set_nested_value("addresses/0/city", "New York")

        assert user_instance.addresses is not None
        assert user_instance.addresses[0].city == "New York", "The city should be set to 'New York'"

    def test_set_nested_value_in_dict(self, user_instance):
        """Test setting nested value in a dictionary field (settings -> theme)."""
        assert user_instance.settings is None

        user_instance.set_nested_value("settings/theme", "dark")

        assert user_instance.settings is not None
        assert user_instance.settings["theme"] == "dark", "The theme should be set to 'dark'"

    def test_set_nested_value_in_list(self, user_instance):
        """Test setting nested value in a list of models (addresses -> 1 -> city)."""
        user_instance.set_nested_value("addresses/1/city", "Los Angeles")

        # Check if the city in the second address is set correctly
        assert user_instance.addresses[1].city == "Los Angeles", (
            "The city at index 1 should be set to 'Los Angeles'"
        )

    def test_set_nested_value_in_optional_field(self, user_instance):
        """Test setting value in an Optional field (addresses)."""
        user_instance.set_nested_value("addresses/0", Address(city="Chicago"))

        # Check if the first address is set correctly
        assert user_instance.addresses is not None
        assert user_instance.addresses[0].city == "Chicago", "The city should be set to 'Chicago'"

    def test_set_nested_value_with_empty_list(self):
        """Test setting value in an empty list of models."""
        user = User(name="Bob", addresses=[])
        user.set_nested_value("addresses/0/city", "Seattle")

        assert user.addresses is not None
        assert user.addresses[0].city == "Seattle", (
            "The first address should have the city 'Seattle'"
        )

    def test_set_nested_value_with_missing_key_in_dict(self, user_instance):
        """Test setting value in a dict when the key does not exist."""
        user_instance.set_nested_value("settings/language", "English")

        assert user_instance.settings["language"] == "English", (
            "The language setting should be 'English'"
        )

    def test_set_nested_value_for_non_existent_field(self):
        """Test attempting to set value for a non-existent field."""
        user = User(name="John")

        with pytest.raises(TypeError):
            user.set_nested_value("non_existent_field", "Some Value")

    def test_set_nested_value_with_invalid_type(self, user_instance):
        """Test setting value with an invalid type."""
        with pytest.raises(ValueError):
            user_instance.set_nested_value(
                "addresses/0/city", 1234
            )  # city should be a string, not an integer

    def test_a_member_of_a_dictionary_is_accepted_like_the_whole_dictionary(self) -> None:
        """The first type of a union does not limit what is accepted. A model is set by its fields."""

        class Prices(PydanticBaseModel):
            by_name: dict[str, Union[float, int, str]] = {}
            by_city: dict[str, Address] = {}

        by_path, whole = Prices(), Prices()
        for member in (8, "7.5"):
            by_path.set_nested_value("by_name/a", member)
            whole.set_nested_value("by_name", {"a": member})
            assert by_path.model_dump() == whole.model_dump()
        for refused in ({"city": "Rome"}, None):
            with pytest.raises(TypeError, match="by_city"):
                by_path.set_nested_value("by_city/a", refused)
        assert by_path.model_dump() == whole.model_dump()

    def test_set_nested_value_with_model_initialization(self):
        """Test setting a value in a model that should initialize a missing model."""
        user = User(name="James", addresses=None)
        user.set_nested_value("addresses/0/city", "Boston")

        assert user.addresses is not None
        assert user.addresses[0].city == "Boston", "The city should be set to 'Boston'"
        assert isinstance(user.addresses[0], Address), (
            "The first address should be an instance of Address"
        )

    def test_track_nested_value_simple_callback(self, user_instance):
        user_instance.set_nested_value("addresses/0/city", "NY")
        assert user_instance.addresses is not None
        assert user_instance.addresses[0].city == "NY"

        callback_calls = []
        def cb(model, path, old, new):
            callback_calls.append((path, old, new))

        user_instance.track_nested_value("addresses/0/city", cb)
        user_instance.set_nested_value("addresses/0/city", "LA")
        assert user_instance.addresses is not None
        assert user_instance.addresses[0].city == "LA"
        assert callback_calls == [("addresses/0/city", "NY", "LA")]

    @pytest.mark.parametrize(
        "path, value",
        [
            ("rates/0", 2.0),
            ("rates/4", 2.0),
            ("rates/0", "nan"),
            ("rates/0", True),
            ("rates/0", 10**309),
            ("rates/-1", 2.0),
        ],
    )
    def test_refused_list_item_changes_nothing(self, path, value):
        class Rates(PydanticBaseModel):
            rates: list[float]

            @model_validator(mode="after")
            def check(self) -> "Rates":
                if max(self.rates) > 1.0:
                    raise ValueError("too high")
                return self

        model = Rates(rates=[0.0, 1.0])
        before = model.model_dump()
        with pytest.raises((ValueError, TypeError)):
            model.set_nested_value(path, value)
        assert model.model_dump() == before

    def test_track_nested_value_prefix_triggers(self, user_instance):
        user_instance.set_nested_value("addresses/0", Address(city="Berlin", postal_code="10000"))
        assert user_instance.addresses is not None
        assert user_instance.addresses[0].city == "Berlin"

        cb_prefix = []
        cb_exact = []

        def cb1(model, path, old, new):
            cb_prefix.append((path, old, new))
        def cb2(model, path, old, new):
            cb_exact.append((path, old, new))

        user_instance.track_nested_value("addresses/0", cb1)
        user_instance.track_nested_value("addresses/0/city", cb2)
        user_instance.set_nested_value("addresses/0/city", "Munich")
        assert user_instance.addresses is not None
        assert user_instance.addresses[0].city == "Munich"

        # Both callbacks should be triggered
        assert cb_prefix == [("addresses/0/city", "Berlin", "Munich")]
        assert cb_exact == [("addresses/0/city", "Berlin", "Munich")]

    def test_track_nested_value_multiple_callbacks_same_path(self, user_instance):
        user_instance.set_nested_value("addresses/0/city", "Berlin")
        calls1 = []
        calls2 = []

        user_instance.track_nested_value("addresses/0/city", lambda lib, path, o, n: calls1.append((path, o, n)))
        user_instance.track_nested_value("addresses/0/city", lambda lib, path, o, n: calls2.append((path, o, n)))
        user_instance.set_nested_value("addresses/0/city", "Stuttgart")

        assert calls1 == [("addresses/0/city", "Berlin", "Stuttgart")]
        assert calls2 == [("addresses/0/city", "Berlin", "Stuttgart")]

    def test_track_nested_value_invalid_path_raises(self, user_instance):
        with pytest.raises(ValueError) as excinfo:
            user_instance.track_nested_value("unknown_field", lambda model, path, o, n: None)
        assert "is invalid" in str(excinfo.value)

        with pytest.raises(ValueError) as excinfo:
            user_instance.track_nested_value("unknown_field/0/city", lambda model, path, o, n: None)
        assert "is invalid" in str(excinfo.value)

    def test_track_nested_value_list_and_dict_path(self):
        class Book(PydanticBaseModel):
            title: str

        class Library(PydanticBaseModel):
            books: list[Book]
            meta: dict[str, str] = {}

        lib = Library(books=[Book(title="A")], meta={"location": "center"})
        assert lib.meta["location"] == "center"
        calls = []

        # For list, only root attribute structure is checked, not indices
        lib.track_nested_value("books/0/title", lambda lib, path, o, n: calls.append((path, o, n)))
        lib.set_nested_value("books/0/title", "B")
        assert lib.books[0].title == "B"
        assert calls == [("books/0/title", "A", "B")]

        # For dict, only root attribute structure is checked
        meta_calls = []
        lib.track_nested_value("meta/location", lambda lib, path, o, n: meta_calls.append((path, o, n)))
        assert lib.meta["location"] == "center"
        lib.set_nested_value("meta/location", "north")
        assert lib.meta["location"] == "north"
        assert meta_calls == [("meta/location", "center", "north")]


class TestPydanticBaseModel:
    def test_valid_pendulum_datetime(self):
        dt = pendulum.now()
        model = PydanticTestModel(datetime_field=dt)
        assert model.datetime_field == dt

    def test_invalid_datetime_string(self):
        with pytest.raises(ValueError):
            PydanticTestModel.model_validate(dict(datetime_field="invalid_datetime"))

    def test_iso8601_serialization(self):
        dt = pendulum.datetime(2024, 12, 21, 15, 0, 0)
        model = PydanticTestModel(datetime_field=dt)
        serialized = model.to_dict()
        expected_dt = to_datetime(dt)
        result_dt = to_datetime(serialized["datetime_field"])
        assert compare_datetimes(result_dt, expected_dt)

    def test_reset_to_defaults(self):
        dt = pendulum.now()
        model = PydanticTestModel(datetime_field=dt, optional_field="some value")
        model.reset_to_defaults()
        assert model.datetime_field == dt
        assert model.optional_field is None

    def test_from_dict_and_to_dict(self):
        dt = pendulum.now()
        model = PydanticTestModel(datetime_field=dt)
        data = model.to_dict()
        restored_model = PydanticTestModel.from_dict(data)
        assert restored_model.datetime_field == dt

    def test_to_json_and_from_json(self):
        dt = pendulum.now()
        model = PydanticTestModel(datetime_field=dt)
        json_data = model.to_json()
        restored_model = PydanticTestModel.from_json(json_data)
        assert restored_model.datetime_field == dt

    def test_field_extra_dict(self):
        field = PydanticTestModel.model_fields["described_field"]
        extra = PydanticTestModel._field_extra_dict(field)
        assert isinstance(extra, dict)
        assert extra.get("description") == "A described string"

    def test_field_description(self):
        result = PydanticTestModel.field_description("described_field")
        assert result == "A described string"

    def test_field_description_missing(self):
        result = PydanticTestModel.field_description("optional_field")
        assert result is None

    def test_field_deprecated(self):
        result = PydanticTestModel.field_deprecated("deprecated_field")
        assert result == "Use new_field instead"

    def test_field_deprecated_missing(self):
        result = PydanticTestModel.field_deprecated("described_field")
        assert result is None

    def test_field_examples(self):
        result = PydanticTestModel.field_examples("example_field")
        assert result == ["a", "b", "c"]

    def test_field_examples_missing(self):
        result = PydanticTestModel.field_examples("optional_field")
        assert result is None


class TestPydanticDateTimeData:
    def test_valid_list_lengths(self):
        data = {
            "timestamps": ["2024-12-21T15:00:00+00:00"],
            "values": [100],
        }
        model = PydanticDateTimeData.model_validate(data)
        timestamps = model.root["timestamps"]
        assert isinstance(timestamps, list)
        assert isinstance(timestamps[0], str)
        assert pendulum.parse(timestamps[0]) == pendulum.parse(
            "2024-12-21T15:00:00+00:00"
        )

    def test_invalid_list_lengths(self):
        data = {
            "timestamps": ["2024-12-21T15:00:00+00:00"],
            "values": [100, 200],
        }
        with pytest.raises(
            ValidationError, match="All lists in the dictionary must have the same length"
        ):
            PydanticDateTimeData.model_validate(data)

    def test_only_none_in_all_lists_is_invalid(self) -> None:
        data = {"values": [100, None], "missing": [None, None]}
        assert PydanticDateTimeData.model_validate(data).root == data

        with pytest.raises(ValidationError, match="Lists cannot contain only None values"):
            PydanticDateTimeData.model_validate({"a": [None], "b": [None]})


class TestPydanticDateTimeDataFrame:
    def test_valid_dataframe(self):
        """Ensure conversion from and to DataFrame preserves index and values."""
        df = pd.DataFrame(
            {
                "value": [100, 200],
            },
            index=pd.to_datetime(["2024-12-21", "2024-12-22"]),
        )
        model = PydanticDateTimeDataFrame.from_dataframe(df)
        result = model.to_dataframe()

        assert len(result.index) == len(df.index)
        for i, dt in enumerate(df.index):
            expected_dt = to_datetime(dt)
            result_dt = to_datetime(result.index[i])
            assert compare_datetimes(result_dt, expected_dt).equal

    def test_datetime_columns_are_converted(self):
        """Values of the named columns are read in the time zone of the data."""
        model = PydanticDateTimeDataFrame(
            data={"2026-07-01T00:00:00Z": {"start": "2026-07-01T10:00:00", "note": "a"}},
            tz="Europe/Berlin",
            datetime_columns=["start"],
        )
        (row,) = model.data.values()
        assert row["start"] == to_datetime("2026-07-01T08:00:00Z")
        assert row["note"] == "a"
        with pytest.raises(ValidationError, match="Invalid datetime value"):
            PydanticDateTimeDataFrame(
                data={"2026-07-01T00:00:00Z": {"start": "soon"}}, datetime_columns=["start"]
            )

        # A missing value (NaT) is no invalid one, also not on the way through JSON.
        df = pd.DataFrame(
            {"start": [pd.Timestamp("2026-07-01T10:00:00Z"), pd.NaT]},
            index=pd.date_range("2026-07-01", periods=2, tz="UTC"),
        )
        model = PydanticDateTimeDataFrame.from_dataframe(df)
        restored = PydanticDateTimeDataFrame.model_validate_json(model.model_dump_json())
        assert restored.to_dataframe()["start"].isna().tolist() == [False, True]

    def test_add_row(self):
        """Verify that a new row can be inserted with matching columns."""
        model = PydanticDateTimeDataFrame(
            data={"2024-12-21T00:00:00": {"value": 100}}, dtypes={"value": "int64"}
        )
        model.add_row("2024-12-22T00:00:00", {"value": 200})

        # Normalize key the same way the model stores it
        key = model._normalize_index("2024-12-22T00:00:00")

        assert key in model.data
        assert model.data[key]["value"] == 200

    def test_add_row_column_mismatch_raises(self):
        """Ensure adding a row with mismatched columns raises ValueError."""
        model = PydanticDateTimeDataFrame(
            data={"2024-12-21T00:00:00": {"value": 100}}, dtypes={"value": "int64"}
        )
        with pytest.raises(ValueError):
            model.add_row("2024-12-22T00:00:00", {"wrong": 200})

    def test_update_row(self):
        """Check updating an existing row's values works."""
        model = PydanticDateTimeDataFrame(
            data={"2024-12-21T00:00:00": {"value": 100}}, dtypes={"value": "int64"}
        )
        model.update_row("2024-12-21T00:00:00", {"value": 999})

        key = model._normalize_index("2024-12-21T00:00:00")
        assert model.data[key]["value"] == 999

    def test_update_row_missing_raises(self):
        """Verify updating a non-existing row raises KeyError."""
        model = PydanticDateTimeDataFrame(
            data={"2024-12-21T00:00:00": {"value": 100}}, dtypes={"value": "int64"}
        )
        with pytest.raises(KeyError):
            model.update_row("2024-12-22T00:00:00", {"value": 999})

    def test_delete_row(self):
        """Ensure rows can be deleted by index."""
        model = PydanticDateTimeDataFrame(
            data={"2024-12-21T00:00:00": {"value": 100}}, dtypes={"value": "int64"}
        )
        model.delete_row("2024-12-21T00:00:00")
        assert "2024-12-21T00:00:00" not in model.data

    def test_set_and_get_value(self):
        """Confirm set_value and get_value operate correctly."""
        model = PydanticDateTimeDataFrame(
            data={"2024-12-21T00:00:00": {"value": 100}}, dtypes={"value": "int64"}
        )
        model.set_value("2024-12-21T00:00:00", "value", 555)
        assert model.get_value("2024-12-21T00:00:00", "value") == 555

    def test_add_column(self):
        """Check that a new column can be added with default value."""
        model = PydanticDateTimeDataFrame(
            data={"2024-12-21T00:00:00": {"value": 100}}, dtypes={"value": "int64"}
        )
        model.add_column("extra", default=0, dtype="int64")

        key = model._normalize_index("2024-12-21T00:00:00")
        assert model.data[key]["extra"] == 0
        assert model.dtypes["extra"] == "int64"

    def test_rename_column(self):
        """Ensure renaming a column updates all rows and dtypes."""
        model = PydanticDateTimeDataFrame(
            data={"2024-12-21T00:00:00": {"value": 100}}, dtypes={"value": "int64"}
        )
        model.rename_column("value", "renamed")

        key = model._normalize_index("2024-12-21T00:00:00")
        assert "renamed" in model.data[key]
        assert "value" not in model.data[key]
        assert model.dtypes["renamed"] == "int64"

    def test_drop_column(self):
        """Verify dropping a column removes it from both data and dtypes."""
        model = PydanticDateTimeDataFrame(
            data={"2024-12-21T00:00:00": {"value": 100, "extra": 1}}, dtypes={"value": "int64", "extra": "int64"}
        )
        model.drop_column("extra")

        key = model._normalize_index("2024-12-21T00:00:00")
        assert "extra" not in model.data[key]
        assert "extra" not in model.dtypes

    @pytest.mark.parametrize("host_timezone", HOST_TIMEZONES)
    def test_index_follows_requested_tz(self, set_other_timezone, host_timezone):
        """The index is rendered in the requested ``tz``, whatever the host timezone (#1592)."""
        set_other_timezone(host_timezone)
        df = pd.DataFrame({"value": [1.0, 2.0]}, index=pd.date_range(UTC_START, periods=2, freq="h"))

        model = PydanticDateTimeDataFrame.from_dataframe(df, tz="Asia/Tokyo")

        assert model.tz == "Asia/Tokyo"
        assert list(model.data) == ["2026-09-16T17:00:00+09:00", "2026-09-16T18:00:00+09:00"]

    @pytest.mark.parametrize("host_timezone", HOST_TIMEZONES)
    def test_index_follows_data_tz(self, set_other_timezone, host_timezone):
        """Without ``tz`` the index keeps the timezone of the data, not the host's (#1592)."""
        set_other_timezone(host_timezone)
        index = pd.date_range(UTC_START, periods=2, freq="h").tz_convert("Europe/Berlin")
        df = pd.DataFrame({"value": [1.0, 2.0]}, index=index)

        model = PydanticDateTimeDataFrame.from_dataframe(df)

        assert model.tz == "Europe/Berlin"
        assert list(model.data) == ["2026-09-16T10:00:00+02:00", "2026-09-16T11:00:00+02:00"]

    @pytest.mark.parametrize(
        "tz, expected_key",
        [
            ("Europe/Berlin", "2026-09-16T10:00:00+02:00"),
            (None, "2026-09-16T08:00:00Z"),
        ],
    )
    def test_validation_renders_index_in_tz(self, set_other_timezone, tz, expected_key):
        """Validated input (e.g. a request body) is rendered in ``tz``, in UTC without one."""
        set_other_timezone("America/New_York")

        model = PydanticDateTimeDataFrame.model_validate(
            {"data": {"2026-09-16T08:00:00+00:00": {"value": 1.0}}, "tz": tz}
        )

        assert list(model.data) == [expected_key]
        assert PydanticDateTimeDataFrame.model_validate_json(model.model_dump_json()).model_dump() == model.model_dump()

    def test_row_access_with_tz_other_than_host(self, set_other_timezone):
        """Row methods find the rows of a frame whose ``tz`` differs from the host timezone."""
        set_other_timezone("America/New_York")
        df = pd.DataFrame({"value": [1.0, 2.0]}, index=pd.date_range(UTC_START, periods=2, freq="h"))
        model = PydanticDateTimeDataFrame.from_dataframe(df, tz="Europe/Berlin")

        model.update_row(to_datetime(UTC_START), {"value": 9.0})

        assert model.get_value("2026-09-16T10:00:00+02:00", "value") == 9.0

    def test_tz_change_and_round_trip(self, set_other_timezone):
        """Assigning ``tz`` re-renders the index; ``to_dataframe`` keeps the instants."""
        set_other_timezone("America/New_York")
        df = pd.DataFrame({"value": [1.0, 2.0]}, index=pd.date_range(UTC_START, periods=2, freq="h"))
        model = PydanticDateTimeDataFrame.from_dataframe(df, tz="Europe/Berlin")

        model.tz = "Asia/Tokyo"

        assert list(model.data) == ["2026-09-16T17:00:00+09:00", "2026-09-16T18:00:00+09:00"]
        result = model.to_dataframe()
        for result_dt, expected_dt in zip(result.index, df.index):
            assert compare_datetimes(to_datetime(result_dt), to_datetime(expected_dt)).equal

    def test_offset_index_gets_a_valid_tz(self, set_other_timezone):
        """A fixed-offset index (pandas names it ``UTC-03:00``) gets its ``Etc/GMT`` zone."""
        set_other_timezone("Europe/Berlin")
        df = pd.DataFrame({"value": [1.0]}, index=pd.to_datetime([OFFSET_START]))

        model = PydanticDateTimeDataFrame.from_dataframe(df)

        assert model.tz == "Etc/GMT+3"
        assert list(model.data) == [OFFSET_START]

    def test_offset_column_gets_a_valid_tz(self, set_other_timezone):
        """Without a timezone-aware index, a fixed-offset datetime column names the zone."""
        set_other_timezone("Europe/Berlin")
        df = pd.DataFrame(
            {"value": [1.0], "date_time": pd.to_datetime([OFFSET_START])},
            index=pd.to_datetime(["2026-09-16T08:00:00"]),
        )

        model = PydanticDateTimeDataFrame.from_dataframe(df)

        assert model.tz == "Etc/GMT+3"


class TestPydanticDateTimeSeries:
    def test_valid_series(self):
        series = pd.Series([100, 200], index=pd.to_datetime(["2024-12-21", "2024-12-22"]))
        model = PydanticDateTimeSeries.from_series(series)
        result = model.to_series()

        # Check index
        assert len(result.index) == len(series.index)
        for i, dt in enumerate(series.index):
            expected_dt = to_datetime(dt)
            result_dt = to_datetime(result.index[i])
            assert compare_datetimes(result_dt, expected_dt).equal

    @pytest.mark.parametrize("host_timezone", HOST_TIMEZONES)
    def test_index_follows_series_tz(self, set_other_timezone, host_timezone):
        """A timezone-aware series keeps its timezone, not the host's (#1592)."""
        set_other_timezone(host_timezone)
        index = pd.date_range(UTC_START, periods=2, freq="h").tz_convert("Europe/Berlin")

        model = PydanticDateTimeSeries.from_series(pd.Series([1.0, 2.0], index=index))

        assert model.tz == "Europe/Berlin"
        assert list(model.data) == ["2026-09-16T10:00:00+02:00", "2026-09-16T11:00:00+02:00"]

    @pytest.mark.parametrize(
        "start, freq, index_tz, tz",
        [
            ("2026-10-25T00:00Z", "30min", "Europe/Berlin", None),
            ("2026-03-29T00:00Z", "30min", "UTC", "Europe/Berlin"),
            ("2026-04-04T14:00Z", "15min", "Australia/Lord_Howe", None),
            ("2026-09-16T08:00:00.25Z", "333ms", "Asia/Kolkata", "UTC"),
            ("2026-09-16T08:00Z", "h", "UTC", "Etc/UTC"),
            ("1880-01-01T00:00Z", "h", "Europe/Berlin", None),  # offset +00:53:28
        ],
    )
    def test_from_series_converts_the_index_at_once(self, monkeypatch, start, freq, index_tz, tz):
        """Not one timestamp after the other, with the same keys, which can be read again."""
        index = pd.date_range(start, periods=8, freq=freq).tz_convert(index_tz)
        expected = [to_datetime(dt, as_string=True, in_timezone=tz or index_tz) for dt in index]
        convert = Mock(wraps=to_datetime)
        monkeypatch.setattr("akkudoktoreos.core.pydantic.to_datetime", convert)

        model = PydanticDateTimeSeries.from_series(pd.Series(range(8), index=index), tz=tz)

        assert convert.call_count == 1
        assert model.data == dict(zip(expected, range(8), strict=True))
        assert list(model.to_series().index) == list(index)

    @pytest.mark.parametrize("host_timezone", HOST_TIMEZONES)
    def test_index_follows_requested_tz(self, set_other_timezone, host_timezone):
        """The index is rendered in the requested ``tz``, whatever the host timezone (#1592)."""
        set_other_timezone(host_timezone)
        series = pd.Series([1.0, 2.0], index=pd.date_range(UTC_START, periods=2, freq="h"))

        model = PydanticDateTimeSeries.from_series(series, tz="Asia/Tokyo")

        assert model.tz == "Asia/Tokyo"
        assert list(model.data) == ["2026-09-16T17:00:00+09:00", "2026-09-16T18:00:00+09:00"]

    @pytest.mark.parametrize(
        "start, expected_tz, expected_key",
        [
            (OFFSET_START, "Etc/GMT+3", OFFSET_START),
            # No Etc/GMT zone for half hours: UTC, same instant.
            ("2026-09-16T13:30:00+05:30", "UTC", "2026-09-16T08:00:00Z"),
        ],
    )
    def test_offset_index_gets_a_valid_tz(
        self, set_other_timezone, start, expected_tz, expected_key
    ):
        """A fixed-offset index (pandas names it e.g. ``UTC-03:00``) gets a zone ``tz`` accepts."""
        set_other_timezone("Europe/Berlin")

        model = PydanticDateTimeSeries.from_series(pd.Series([1.0], index=pd.to_datetime([start])))

        assert model.tz == expected_tz
        assert list(model.data) == [expected_key]

    def test_tz_change_and_round_trip(self, set_other_timezone):
        """Assigning ``tz`` re-renders the index; ``to_series`` keeps the instants."""
        set_other_timezone("America/New_York")
        series = pd.Series([1.0, 2.0], index=pd.date_range(UTC_START, periods=2, freq="h"))
        model = PydanticDateTimeSeries.from_series(series.copy(), tz="Europe/Berlin")

        model.tz = "Asia/Tokyo"

        assert list(model.data) == ["2026-09-16T17:00:00+09:00", "2026-09-16T18:00:00+09:00"]
        result = model.to_series()
        for result_dt, expected_dt in zip(result.index, series.index):
            assert compare_datetimes(to_datetime(result_dt), to_datetime(expected_dt)).equal

    def test_naive_series_uses_host_timezone(self, set_other_timezone):
        """A naive index has no timezone of its own: ``tz`` and the keys use the host's."""
        host_timezone = set_other_timezone("Asia/Singapore")
        timestamp = pd.Timestamp("2026-09-16T16:00:00")

        model = PydanticDateTimeSeries.from_series(pd.Series([1.0], index=[timestamp]))

        assert model.tz == host_timezone
        (key,) = model.data
        assert key.endswith("+08:00")
        assert compare_datetimes(to_datetime(key), to_datetime(timestamp)).equal

    @pytest.mark.parametrize(
        "tz, expected_key",
        [
            ("Europe/Berlin", "2026-09-16T10:00:00+02:00"),
            (None, "2026-09-16T08:00:00Z"),
        ],
    )
    def test_validation_renders_index_in_tz(self, set_other_timezone, tz, expected_key):
        """Validated input (e.g. a request body) is rendered in ``tz``, in UTC without one."""
        set_other_timezone("America/New_York")

        model = PydanticDateTimeSeries.model_validate(
            {"data": {"2026-09-16T08:00:00+00:00": 1.0}, "tz": tz}
        )

        assert list(model.data) == [expected_key]
        assert PydanticDateTimeSeries.model_validate_json(model.model_dump_json()).model_dump() == model.model_dump()


class TestValidatedIndexInstants:
    """The instants of validated keys are the ones measured in d3745ea0.

    A key without a timezone is a local time of the host, also if ``tz`` is another zone. A key
    with a timezone is always the same instant.
    """

    BERLIN = [
        ("2026-09-16T10:00:00", "2026-09-16T08:00:00Z"),
        ("2026-09-16 10:00", "2026-09-16T08:00:00Z"),
        ("2026-12-16T10:00:00", "2026-12-16T09:00:00Z"),
        ("2026-09-16", "2026-09-15T22:00:00Z"),
        # 2:00 to 3:00 does not exist
        ("2027-03-28T01:30:00", "2027-03-28T00:30:00Z"),
        ("2027-03-28T02:30:00", "2027-03-28T01:30:00Z"),
        ("2027-03-28T03:30:00", "2027-03-28T01:30:00Z"),
        # 2:00 to 3:00 exists twice
        ("2026-10-25T01:30:00", "2026-10-24T23:30:00Z"),
        ("2026-10-25T02:30:00", "2026-10-25T01:30:00Z"),
        ("2026-10-25T03:30:00", "2026-10-25T02:30:00Z"),
    ]
    AWARE = [
        ("2026-09-16T10:00:00Z", "2026-09-16T10:00:00Z"),
        ("2026-09-16T10:00:00+02:00", "2026-09-16T08:00:00Z"),
        ("2026-09-16T10:00:00-05:00", "2026-09-16T15:00:00Z"),
        ("2026-10-25T02:30:00+02:00", "2026-10-25T00:30:00Z"),
        ("2026-10-25T02:30:00+01:00", "2026-10-25T01:30:00Z"),
    ]

    def check(self, key: str, tz: Optional[str], instant: str) -> None:
        expected = to_datetime(instant, as_string=True, in_timezone=tz or "UTC")
        series = PydanticDateTimeSeries.model_validate({"data": {key: 1.0}, "tz": tz})
        frame = PydanticDateTimeDataFrame.model_validate({"data": {key: {"v": 1.0}}, "tz": tz})
        for _ in range(2):
            assert list(series.data) == list(frame.data) == [expected]
            for index in (series.to_series().index, frame.to_dataframe().index):
                assert pd.Timestamp(index[0]) == pd.Timestamp(instant)
            series = type(series).model_validate_json(series.model_dump_json())
            frame = type(frame).model_validate_json(frame.model_dump_json())

    @pytest.mark.parametrize("tz", ["Europe/Berlin", "America/New_York", "UTC", None])
    @pytest.mark.parametrize("key, instant", BERLIN + AWARE)
    def test_host_in_berlin(
        self, key: str, instant: str, tz: Optional[str], set_other_timezone: Any
    ) -> None:
        set_other_timezone("Europe/Berlin")
        self.check(key, tz, instant)

    @pytest.mark.parametrize("tz", ["Europe/Berlin", "UTC", None])
    @pytest.mark.parametrize(
        "key, instant", [("2026-09-16T10:00:00", "2026-09-16T10:00:00Z"), *AWARE]
    )
    def test_host_in_utc(
        self, key: str, instant: str, tz: Optional[str], set_other_timezone: Any
    ) -> None:
        set_other_timezone("UTC")
        self.check(key, tz, instant)

    @pytest.mark.parametrize("host", ["UTC", "Europe/Berlin"])
    @pytest.mark.parametrize("tz", ["Europe/Berlin", "America/New_York", "UTC", None])
    @pytest.mark.parametrize("key, instant", BERLIN + AWARE)
    def test_row_access_finds_the_validated_key(
        self, key: str, instant: str, tz: Optional[str], host: str, set_other_timezone: Any
    ) -> None:
        set_other_timezone(host)
        frame = PydanticDateTimeDataFrame.model_validate({"data": {key: {"v": 1.0}}, "tz": tz})
        assert frame.get_value(key, "v") == 1.0
        frame.update_row(key, {"v": 2.0})
        frame.add_row(key, {"v": 3.0})
        assert list(frame.data.values()) == [{"v": 3.0}]
        frame.delete_row(key)
        assert frame.data == {}
