import errno
import json
import os
import socket
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import Mock, patch

import numpy as np
import pytest
from pydantic import ValidationError

from akkudoktoreos.config.config import (
    MINIMUM_CONFIG_CONTENT,
    ConfigEOS,
    GeneralSettings,
    SettingsEOS,
)
from akkudoktoreos.core.version import __version__
from akkudoktoreos.devices.devices import DevicesCommonSettings
from akkudoktoreos.utils.datetimeutil import to_datetime


def assert_values_equal(actual, expected):
    """Compare values, handling lists and numpy arrays."""
    if isinstance(actual, (list, np.ndarray)) or isinstance(expected, (list, np.ndarray)):
        # Convert both to numpy arrays for comparison
        actual_arr = np.array(actual)
        expected_arr = np.array(expected)
        assert np.array_equal(actual_arr, expected_arr), f"Expected {expected_arr}, but got {actual_arr}"
    else:
        assert actual == expected, f"Expected {expected}, but got {actual}"


# ------------------------------------
# Runtime settings priority (issue #1303)
# ------------------------------------


@pytest.fixture
def config_eos_file(config_eos_factory) -> ConfigEOS:
    """ConfigEOS with the EOS configuration file as an active settings source."""
    return config_eos_factory(
        init={
            "with_init_settings": True,
            "with_env_settings": True,
            "with_dotenv_settings": False,
            "with_file_settings": True,
            "with_file_secret_settings": False,
        }
    )


def write_config_file(config_eos: ConfigEOS, settings: dict[str, Any]) -> None:
    """Write settings to the EOS configuration file and load them."""
    settings = {"general": {"version": config_eos.general.version}, **settings}
    config_file_path = config_eos.general.config_file_path
    assert config_file_path is not None
    config_file_path.write_text(json.dumps(settings), encoding="utf-8")
    config_eos.reset_settings()


class TestConfigEOS:
    """Configuration loading and runtime overrides without the ConfigMixin patch."""

    @pytest.fixture(autouse=True)
    def config_mixin(self):
        """Exercise real configuration lookup within this class."""
        pass

    def test_fixture_new_config_file(self, config_default_dirs):
        """Assure fixture stash_config_file is working."""
        config_default_dir_user, config_default_dir_cwd, _, _ = config_default_dirs

        config_file_user = config_default_dir_user.joinpath(ConfigEOS.CONFIG_FILE_NAME)
        config_file_cwd = config_default_dir_cwd.joinpath(ConfigEOS.CONFIG_FILE_NAME)

        assert not config_file_user.exists()
        assert not config_file_cwd.exists()

    def test_config_constants(self, config_eos):
        """Test config constants are the way expected by the tests."""
        assert config_eos.APP_NAME == "net.akkudoktor.eos"
        assert config_eos.APP_AUTHOR == "akkudoktor"
        assert config_eos.EOS_DIR == "EOS_DIR"
        assert config_eos.ENCODING == "UTF-8"
        assert config_eos.CONFIG_FILE_NAME == "EOS.config.json"

    def test_computed_paths(self, config_eos, monkeypatch):
        """Test computed paths for output and cache."""

        # Ensure we do not have the environment patched by conftest.py
        monkeypatch.delenv("EOS_GENERAL__DATA_FOLDER_PATH", raising=False)
        monkeypatch.delenv("EOS_GENERAL__DATA_CACHE_SUBPATH", raising=False)
        monkeypatch.delenv("EOS_GENERAL__DATA_OUTPUT_SUBPATH", raising=False)

        # Don't actually try to create the data folder
        with patch("pathlib.Path.mkdir"), \
             patch("pathlib.Path.is_dir", return_value=True), \
             patch("pathlib.Path.exists", return_value=True):
            config_eos.merge_settings_from_dict(
                {
                    "general": {
                        "data_folder_path": "/base/data",
                        "data_output_subpath": "extra/output",
                    },
                    "cache": {
                        "subpath": "somewhere/cache",
                    },
                }
            )
        assert config_eos.general.data_folder_path == Path("/base/data")
        assert config_eos.general.data_output_path == Path("/base/data/extra/output")
        assert config_eos.cache.path() == Path("/base/data/somewhere/cache")
        # Check non configurable pathes
        assert config_eos.package_root_path == Path(__file__).parent.parent.resolve().joinpath(
            "src/akkudoktoreos"
        )
        # reset settings so the config_eos fixture can verify the default paths
        config_eos.reset_settings()

    def test_config_from_env(self, monkeypatch, config_eos):
        """Test configuration from env."""
        assert config_eos.server.port == 8503
        assert config_eos.server.eosdash_port == 8504

        monkeypatch.setenv("EOS_SERVER__PORT", "8553")
        monkeypatch.setenv("EOS_SERVER__EOSDASH_PORT", "8555")

        config_eos.reset_settings()

        assert config_eos.server.port == 8553
        assert config_eos.server.eosdash_port == 8555

    def test_config_ipaddress(self, monkeypatch, config_eos):
        """Validate configured IPs and hostnames without DNS, which may fail."""
        resolver = Mock(side_effect=socket.gaierror("no name service"))
        monkeypatch.setattr("akkudoktoreos.server.server.socket.gethostbyname", resolver)
        assert config_eos.server.host == "127.0.0.1"

        monkeypatch.setenv("EOS_SERVER__HOST", "0.0.0.0")
        config_eos.reset_settings()
        assert config_eos.server.host == "0.0.0.0"

        monkeypatch.setenv("EOS_SERVER__HOST", "mail.akkudoktor.net")
        config_eos.reset_settings()
        assert config_eos.server.host == "mail.akkudoktor.net"

        for mistyped in ("192.0.2.300", "eos_host"):
            with pytest.raises(ValueError, match="Not a valid hostname"):
                config_eos.set_nested_value("server/host", mistyped)

        # keep last
        monkeypatch.setenv("EOS_SERVER__HOST", "localhost")
        config_eos.reset_settings()
        assert config_eos.server.host == "localhost"
        resolver.assert_not_called()

    def test_singleton_behavior(self, config_eos, config_default_dirs, monkeypatch):
        """Test that ConfigEOS behaves as a singleton."""
        config_eos.reset_instance()

        monkeypatch.setenv("EOS_CONFIG_DIR", str(config_default_dirs[0]))

        instance1 = ConfigEOS()
        instance2 = ConfigEOS()

        assert instance1 is not config_eos
        assert instance1 is instance2
        assert instance1._config_file_path == instance2._config_file_path

    def test_config_file_priority(self, config_default_dirs):
        """Test config file priority.

        Priority is:
            1. environment variable directory
            2. user configuration directory
            3. current working directory
        """

        config_default_dir_user, config_default_dir_cwd, _, _ = config_default_dirs
        config_file_cwd = Path(config_default_dir_cwd) / ConfigEOS.CONFIG_FILE_NAME
        config_file_user = Path(config_default_dir_user) / ConfigEOS.CONFIG_FILE_NAME

        assert not config_file_cwd.exists()
        assert not config_file_user.exists()

        # current working directory (prio 3)
        config_file_cwd.write_text("{}")

        config_eos = ConfigEOS()
        config_eos.update()
        assert config_eos.general.config_file_path == config_file_cwd

        # user configuration directory (prio 2)
        config_file_user.parent.mkdir()
        config_file_user.write_text("{}")

        config_eos.update()
        assert config_eos.general.config_file_path == config_file_user

    @patch("akkudoktoreos.config.config.user_config_dir")
    def test_get_config_file_path(self, user_config_dir_patch, config_eos, config_default_dirs, monkeypatch):
        """Test that _get_config_file_path identifies the correct config file."""
        config_default_dir_user, _, _, _ = config_default_dirs
        user_config_dir_patch.return_value = str(config_default_dir_user)

        def cfg_file(dir: Path) -> Path:
            # Match production directory normalization, including macOS /var aliases.
            return dir.resolve().joinpath(ConfigEOS.CONFIG_FILE_NAME)

        # Config newly created from fixture with fresh user config directory
        assert config_eos._get_config_file_path() == (cfg_file(config_default_dir_user), True)
        cfg_file(config_default_dir_user).unlink()

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_dir_path = Path(temp_dir)
            monkeypatch.setenv("EOS_DIR", str(temp_dir_path))
            monkeypatch.delenv("EOS_CONFIG_DIR", raising=False)
            assert config_eos._get_config_file_path() == (cfg_file(temp_dir_path), False)

            monkeypatch.setenv("EOS_CONFIG_DIR", "config")
            config_dir = temp_dir_path / "config"
            config_dir.mkdir(exist_ok=True)
            assert config_eos._get_config_file_path() == (
                cfg_file(config_dir),
                False,
            )

            monkeypatch.setenv("EOS_CONFIG_DIR", str(temp_dir_path / "config2"))
            config_dir = temp_dir_path / "config2"
            config_dir.mkdir(exist_ok=True)
            assert config_eos._get_config_file_path() == (
                cfg_file(config_dir),
                False,
            )

            monkeypatch.delenv("EOS_DIR")
            monkeypatch.setenv("EOS_CONFIG_DIR", "config3")
            assert config_eos._get_config_file_path() == (cfg_file(config_default_dir_user), False)

            monkeypatch.setenv("EOS_CONFIG_DIR", str(temp_dir_path / "config3"))
            config_dir = temp_dir_path / "config3"
            config_dir.mkdir(exist_ok=True)
            assert config_eos._get_config_file_path() == (
                cfg_file(config_dir),
                False,
            )

    @patch("akkudoktoreos.config.config.user_config_dir")
    def test_first_config_file_goes_to_the_user_config_dir(
        self, user_config_dir_patch, config_eos, monkeypatch, tmp_path
    ):
        """The working directory of the first start does not matter."""
        user_dir = tmp_path / "user" / "eos"
        user_config_dir_patch.return_value = str(user_dir)
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("EOS_DIR", raising=False)
        monkeypatch.delenv("EOS_CONFIG_DIR", raising=False)
        expected = user_dir.resolve() / ConfigEOS.CONFIG_FILE_NAME
        assert config_eos._get_config_file_path() == (expected, False)

        # Without a home directory there is only the working directory.
        monkeypatch.setattr("akkudoktoreos.config.config.os.access", lambda path, mode: False)
        assert config_eos._get_config_file_path()[0].parent == Path.cwd()

    @patch("akkudoktoreos.config.config.user_config_dir")
    def test_missing_eos_config_dir_is_created(
        self, user_config_dir_patch, config_eos, monkeypatch, tmp_path
    ):
        """A new config file goes to EOS_CONFIG_DIR, also if the directory is still missing."""
        eos_dir = tmp_path / "eos"
        eos_dir.mkdir()
        config_dir = tmp_path / "data" / "config"
        user_config_dir_patch.return_value = str(tmp_path / "user")
        monkeypatch.chdir(eos_dir)
        monkeypatch.setenv("EOS_DIR", str(eos_dir))
        monkeypatch.setenv("EOS_CONFIG_DIR", str(config_dir))
        expected = config_dir.resolve() / ConfigEOS.CONFIG_FILE_NAME

        assert config_eos._get_config_file_path() == (expected, False)

        config_eos.update()
        assert expected.exists()
        assert not (eos_dir / ConfigEOS.CONFIG_FILE_NAME).exists()

    @patch("akkudoktoreos.config.config.user_config_dir")
    def test_missing_eos_config_dir_keeps_existing_config_file(
        self, user_config_dir_patch, config_eos, monkeypatch, tmp_path
    ):
        """An existing config file is still found if EOS_CONFIG_DIR is missing."""
        user_config_dir_patch.return_value = str(tmp_path / "user")
        existing = tmp_path.resolve() / ConfigEOS.CONFIG_FILE_NAME
        existing.write_text("{}", encoding="utf-8")
        monkeypatch.setenv("EOS_DIR", str(tmp_path))
        monkeypatch.setenv("EOS_CONFIG_DIR", str(tmp_path / "missing"))

        assert config_eos._get_config_file_path() == (existing, True)

    def test_config_copy(self, config_eos, monkeypatch):
        """Test if the config is copied to the provided path."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_folder_path = Path(temp_dir)
            temp_config_file_path = temp_folder_path.joinpath(config_eos.CONFIG_FILE_NAME).resolve()
            monkeypatch.setenv("EOS_CONFIG_DIR", str(temp_folder_path))
            assert not temp_config_file_path.exists()
            with patch("akkudoktoreos.config.config.user_config_dir", return_value=temp_dir):
                assert config_eos._get_config_file_path() == (temp_config_file_path, False)
                config_eos.update()
            assert temp_config_file_path.exists()

    @pytest.mark.parametrize(
        "latitude, longitude, expected_timezone",
        [
            (40.7128, -74.0060, "America/New_York"),  # Valid latitude/longitude
            (None, None, None),  # No location
            (51.5074, -0.1278, "Europe/London"),  # Another valid location
            (51.48, 0.0, "Europe/London"),  # On the prime meridian
            (0.0, 32.45, "Africa/Kampala"),  # On the equator
        ],
    )
    def test_config_common_settings_valid(self, latitude, longitude, expected_timezone):
        """Test valid settings for GeneralSettings."""
        general_settings = GeneralSettings(
            latitude=latitude,
            longitude=longitude,
        )
        assert general_settings.latitude == latitude
        assert general_settings.longitude == longitude
        assert general_settings.timezone == expected_timezone

    @pytest.mark.parametrize(
        "field_name, invalid_value, expected_error",
        [
            ("latitude", -91.0, "Input should be greater than or equal to -90"),
            ("latitude", 91.0, "Input should be less than or equal to 90"),
            ("longitude", -181.0, "Input should be greater than or equal to -180"),
            ("longitude", 181.0, "Input should be less than or equal to 180"),
        ],
    )
    def test_config_common_settings_invalid(self, field_name, invalid_value, expected_error):
        """Test invalid settings for PredictionCommonSettings."""
        valid_data = {
            "latitude": 40.7128,
            "longitude": -74.0060,
        }
        assert GeneralSettings.model_validate(valid_data) is not None
        valid_data[field_name] = invalid_value

        with pytest.raises(ValidationError, match=expected_error):
            GeneralSettings.model_validate(valid_data)

    def test_config_common_settings_no_location(self):
        """Test that timezone is None when latitude and longitude are not provided."""
        settings = GeneralSettings(latitude=None, longitude=None)
        assert settings.timezone is None

    def test_config_common_settings_with_location(self):
        """Test that timezone is correctly computed when latitude and longitude are provided."""
        settings = GeneralSettings(latitude=34.0522, longitude=-118.2437)
        assert settings.timezone == "America/Los_Angeles"

    def test_config_common_settings_timezone_none_when_coordinates_missing(self):
        """Test that timezone is None when latitude or longitude is missing."""
        config_no_latitude = GeneralSettings(latitude=None, longitude=-74.0060)
        config_no_longitude = GeneralSettings(latitude=40.7128, longitude=None)
        config_no_coords = GeneralSettings(latitude=None, longitude=None)

        assert config_no_latitude.timezone is None
        assert config_no_longitude.timezone is None
        assert config_no_coords.timezone is None

    @pytest.mark.parametrize(
        "path, value, expected, exception",
        [
            # Correct value assignment
            (
                "general/latitude",
                42.0,
                [("general.latitude", 42.0), ("general.longitude", 13.405)],
                None,
            ),
            # Correct value assignment (trailing /)
            (
                "general/latitude/",
                41,
                [("general.latitude", 41.0), ("general.longitude", 13.405)],
                None,
            ),
            # Correct value assignment (cast)
            (
                "general/latitude",
                "43.0",
                [("general.latitude", 43.0), ("general.longitude", 13.405)],
                None,
            ),
            # Invalid value assignment (constraint)
            (
                "general/latitude",
                91.0,
                [("general.latitude", 52.52), ("general.longitude", 13.405)],
                ValueError,
            ),
            # Invalid value assignment (type)
            (
                "general/latitude",
                "test",
                [("general.latitude", 52.52), ("general.longitude", 13.405)],
                ValueError,
            ),
            # Invalid path
            (
                "general/latitude/test",
                "",
                [("general.latitude", 52.52), ("general.longitude", 13.405)],
                KeyError,
            ),
            # Correct value nested assignment
            (
                "general",
                {"latitude": 22},
                [("general.latitude", 22.0), ("general.longitude", 13.405)],
                None,
            ),
            # Invalid value nested assignment
            (
                "general",
                {"latitude": "test"},
                [("general.latitude", 52.52), ("general.longitude", 13.405)],
                ValueError,
            ),
            # Correct value assignment - preparation for list
            (
                "devices/max_home_appliances",
                1,
                [("devices.max_home_appliances", 1), ],
                None,
            ),
            # Correct value to generate a windows list
            (
                "devices/home_appliances",
                {
                    "dishwasher1": {
                        "device_id": "dishwasher1",
                        "consumption_wh": 2000,
                        "duration_h": 3,
                        "cycle_time_windows": {
                            "windows": [
                                {
                                    "start_time": "08:00",
                                    "duration": "5 hours",
                                    "value": 0,
                                },
                                {
                                    "start_time": "15:00",
                                    "duration": "3 hours",
                                    "value": 0,
                                },
                            ],
                        },
                    },
                },
                [
                    ("devices.home_appliances['dishwasher1'].device_id", "dishwasher1"),
                    ("devices.home_appliances['dishwasher1'].consumption_wh", 2000),
                    ("devices.home_appliances['dishwasher1'].duration_h", 3),
                ],
                None,
            ),
            # Invalid value for list
            (
                "devices/home_appliances/dishwasher1/cycle_time_windows/windows",
                "invalid",
                [
                    (
                        "devices.home_appliances['dishwasher1'].cycle_time_windows",
                        [
                            {
                                "start_time": "08:00",
                                "duration": "5 hours",
                                "value": 0,
                            },
                            {
                                "start_time": "15:00",
                                "duration": "3 hours",
                                "value": 0,
                            },
                        ],
                    )
                ],
                ValueError,
            ),
            # Invalid index (out of bound)
            (
                "devices/home_appliances/dishwasher1/cycle_time_windows/windows/10",
                {
                    "start_time": "17:00",
                    "duration": "1 hour",
                    "value": 0,
                },
                [
                    (
                        "devices.home_appliances['dishwasher1'].cycle_time_windows.windows[10]",
                        {
                            "start_time": "17:00",
                            "duration": "1 hour",
                            "value": 0,
                        },
                    )
                ],
                TypeError,
            ),
            # Invalid index (no number)
            (
                "devices/home_appliances/dishwasher1/cycle_time_windows/windows/test",
                {
                    "start_time": "17:00",
                    "duration": "1 hour",
                    "value": 0,
                },
                [
                    (
                        "devices.home_appliances['dishwasher1'].cycle_time_windows.windows[0]",
                        {
                            "start_time": "08:00",
                            "duration": "5 hours",
                            "value": 0,
                        },
                    )
                ],
                IndexError,
            ),
            # Unset value (set None)
            (
                "devices/home_appliances/dishwasher1/cycle_time_windows/windows/0",
                None,
                [
                    (
                        "devices.home_appliances['dishwasher1'].cycle_time_windows.windows[0]",
                        {
                            "start_time": "08:00",
                            "duration": "5 hours",
                            "value": 0,
                        },
                    )
                ],
                TypeError,
            ),
        ],
    )
    def test_set_nested_key(self, path, value, expected, exception, config_eos):
        if not exception:
            config_eos.set_nested_value(path, value)
            for expected_path, expected_value in expected:
                actual_value = eval(f"config_eos.{expected_path}")
                assert_values_equal(actual_value, expected_value)
        else:
            try:
                config_eos.set_nested_value(path, value)
                for expected_path, expected_value in expected:
                    actual_value = eval(f"config_eos.{expected_path}")
                    assert_values_equal(actual_value, expected_value)
                pytest.fail(
                    f"Expected exception {exception} but none was raised. Set '{expected_path}' to '{actual_value}'"
                )
            except Exception as e:
                assert isinstance(e, exception), (
                    f"Expected exception {exception}, but got {type(e)}: {e}"
                )

    def test_set_nested_key_read_only_computed_field(self, config_eos):
        """Setting a computed field is reported as read-only, not as missing."""
        path = "adapter/homeassistant/eos_device_instruction_entity_ids"
        with pytest.raises(TypeError, match="read-only computed field"):
            config_eos.set_nested_value(path, ["sensor.eos_battery1"])

    def test_set_nested_key_unknown_field_still_reports_missing(self, config_eos):
        """A field that does not exist keeps the original 'does not exist' message."""
        with pytest.raises(TypeError, match="does not exist in model"):
            config_eos.set_nested_value("adapter/homeassistant/no_such_field", 1)

    @pytest.mark.parametrize(
        "path, expected_value, exception",
        [
            ("general/latitude", 52.52, None),
            ("general/latitude/", 52.52, None),
            ("general/latitude/test", None, KeyError),
        ],
    )
    def test_get_nested_key(self, path, expected_value, exception, config_eos):
        if not exception:
            assert config_eos.get_nested_value(path) == expected_value
        else:
            with pytest.raises(exception):
                config_eos.get_nested_value(path)

    def test_merge_settings_from_dict_invalid(self, config_eos):
        """Test merging invalid data."""
        invalid_settings = {
            "general": {
                "latitude": "invalid_latitude"  # Should be a float
            },
        }

        with pytest.raises(Exception):  # Pydantic ValidationError expected
            config_eos.merge_settings_from_dict(invalid_settings)

    def test_merge_settings_partial(self, config_eos):
        """Test merging only a subset of settings."""

        partial_settings: dict[str, Any] = {
            "general": {
                "latitude": 51.1657  # Only latitude is updated
            },
        }

        config_eos.merge_settings_from_dict(partial_settings)
        assert config_eos.general.latitude == 51.1657
        assert config_eos.general.longitude == 13.405  # Should remain unchanged

        #-----------------

        partial_settings = {
            "weather": {
                "provider": "BrightSky",
            },
        }

        config_eos.merge_settings_from_dict(partial_settings)
        assert config_eos.weather.provider == "BrightSky"

        #-----------------

        partial_settings = {
            "general": {
                "latitude": None,
            },
            "weather": {
                "provider": "ClearOutside",
            },
        }

        config_eos.merge_settings_from_dict(partial_settings)
        assert config_eos.general.latitude is None
        assert config_eos.weather.provider == "ClearOutside"

        # Assure update keeps same values
        config_eos.update()
        assert config_eos.general.latitude is None
        assert config_eos.weather.provider == "ClearOutside"

        #-----------------

        partial_settings = {
            "devices": {
                "max_electric_vehicles": 1,
                "electric_vehicles": {
                    "ev1": {"charge_rates": [0.0, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0],}
                },
            }
        }

        config_eos.merge_settings_from_dict(partial_settings)
        assert config_eos.devices.max_electric_vehicles == 1
        assert len(config_eos.devices.electric_vehicles) == 1
        assert_values_equal(config_eos.devices.electric_vehicles["ev1"].charge_rates, [0.0, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0])

        # Assure re-apply generates the same config
        config_eos.merge_settings_from_dict(partial_settings)
        assert config_eos.devices.max_electric_vehicles == 1
        assert len(config_eos.devices.electric_vehicles) == 1
        assert_values_equal(config_eos.devices.electric_vehicles["ev1"].charge_rates, [0.0, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0])

        # Assure update keeps same values
        config_eos.update()
        assert config_eos.devices.max_electric_vehicles == 1
        assert len(config_eos.devices.electric_vehicles) == 1
        assert_values_equal(config_eos.devices.electric_vehicles["ev1"].charge_rates, [0.0, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0])

    def test_merge_settings_empty(self, config_eos):
        """Test merging an empty dictionary does not change settings."""
        original_latitude = config_eos.general.latitude

        config_eos.merge_settings_from_dict({})  # No changes

        assert config_eos.general.latitude == original_latitude  # Should remain unchanged

    def test_merge_settings_overrides_config_file(self, config_eos_file):
        """Runtime settings take precedence over the EOS configuration file."""
        write_config_file(
            config_eos_file,
            {
                "optimization": {"measurement_max_age_seconds": 200},
                "pvforecast": {
                    "planes": [
                        {"surface_tilt": 30.0, "surface_azimuth": azimuth, "peakpower": 5.0}
                        for azimuth in (0.0, 90.0, 180.0, 270.0)
                    ]
                },
            },
        )
        assert config_eos_file.optimization.measurement_max_age_seconds == 200
        assert len(config_eos_file.pvforecast.planes) == 4

        config_eos_file.merge_settings_from_dict(
            {
                "optimization": {"measurement_max_age_seconds": 300},
                "pvforecast": {
                    "planes": [{"surface_tilt": 30.0, "surface_azimuth": 180.0, "peakpower": 5.0}]
                },
            }
        )

        assert config_eos_file.optimization.measurement_max_age_seconds == 300
        assert len(config_eos_file.pvforecast.planes) == 1

    def test_merge_settings_overrides_env(self, config_eos_file, monkeypatch):
        """Runtime settings take precedence over environment variables."""
        monkeypatch.setenv("EOS_OPTIMIZATION__MEASUREMENT_MAX_AGE_SECONDS", "150")
        config_eos_file.reset_settings()
        assert config_eos_file.optimization.measurement_max_age_seconds == 150

        config_eos_file.merge_settings_from_dict({"optimization": {"measurement_max_age_seconds": 300}})

        assert config_eos_file.optimization.measurement_max_age_seconds == 300

    def test_env_overrides_config_file_after_merge(self, config_eos_file, monkeypatch):
        """Environment variables keep precedence over the config file for untouched keys."""
        write_config_file(config_eos_file, {"server": {"port": 9000}})
        monkeypatch.setenv("EOS_SERVER__PORT", "9500")
        config_eos_file.reset_settings()
        assert config_eos_file.server.port == 9500

        # A runtime update of an unrelated key must not freeze the env value
        config_eos_file.merge_settings_from_dict({"general": {"latitude": 51.1657}})
        assert config_eos_file.general.latitude == 51.1657
        assert config_eos_file.server.port == 9500

        monkeypatch.setenv("EOS_SERVER__PORT", "9600")
        config_eos_file.reset_settings()
        assert config_eos_file.server.port == 9600

    def test_reset_settings_drops_runtime_settings(self, config_eos_file):
        """Reset drops runtime settings and falls back to the config file."""
        write_config_file(config_eos_file, {"optimization": {"measurement_max_age_seconds": 200}})

        config_eos_file.merge_settings_from_dict({"optimization": {"measurement_max_age_seconds": 300}})
        assert config_eos_file.optimization.measurement_max_age_seconds == 300

        config_eos_file.reset_settings()
        assert config_eos_file.optimization.measurement_max_age_seconds == 200

    def test_settings_generation_changes_with_every_settings_change(self, config_eos):
        """Merge, nested set, failed set, reset and update each start a new generation."""
        seen = [config_eos.settings_generation()]

        def changed() -> None:
            generation = config_eos.settings_generation()
            assert generation not in seen
            seen.append(generation)

        assert config_eos.settings_generation() == seen[-1]
        config_eos.merge_settings_from_dict({"prediction": {"hours": 72}})
        changed()
        config_eos.set_nested_value("prediction/historic_hours", 72)
        changed()
        with pytest.raises(ValueError):
            config_eos.set_nested_value("prediction/hours", "not a number")
        changed()
        config_eos.reset_settings()
        changed()
        config_eos.update()
        changed()
        assert config_eos.settings_generation() == seen[-1]

    def test_set_nested_value_survives_merge(self, config_eos_file):
        """Granular updates are not lost by a later bulk update."""
        write_config_file(
            config_eos_file,
            {
                "general": {"latitude": 48.0},
                "optimization": {"measurement_max_age_seconds": 200},
                "pvforecast": {
                    "planes": [
                        {"surface_tilt": 30.0, "surface_azimuth": azimuth, "peakpower": 5.0}
                        for azimuth in (0.0, 90.0)
                    ]
                },
            },
        )

        config_eos_file.set_nested_value("optimization/measurement_max_age_seconds", 400)
        # A list index can not be expressed by the settings dictionary
        config_eos_file.set_nested_value("pvforecast/planes/1/peakpower", 9.9)
        # Clearing a value must not be reverted by the config file either
        config_eos_file.set_nested_value("general/latitude", None)

        config_eos_file.merge_settings_from_dict({"server": {"port": 8600}})

        assert config_eos_file.server.port == 8600
        assert config_eos_file.optimization.measurement_max_age_seconds == 400
        assert config_eos_file.pvforecast.planes[1].peakpower == 9.9
        assert config_eos_file.general.latitude is None

    def test_revert_settings_restores_backup(self, config_eos_file):
        """Revert restores the backup values even if the config file differs."""
        write_config_file(config_eos_file, {"optimization": {"measurement_max_age_seconds": 200}})

        config_file_path = config_eos_file.general.config_file_path
        assert config_file_path is not None
        backup_path = config_file_path.with_suffix(".backup")
        backup_path.write_text(
            json.dumps(
                {
                    "general": {"version": config_eos_file.general.version},
                    "optimization": {"measurement_max_age_seconds": 500},
                }
            ),
            encoding="utf-8",
        )

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.measurement_max_age_seconds == 500

    @staticmethod
    def write_backup(config: ConfigEOS, settings: dict[str, Any]) -> None:
        """Write settings of the current version as the backup `backup`."""
        config_file_path = config.general.config_file_path
        assert config_file_path is not None
        config_file_path.with_suffix(".backup").write_text(
            json.dumps({"general": {"version": __version__}, **settings}), encoding="utf-8"
        )

    @pytest.mark.parametrize("backup", [{"ems": {"mode": "DISABLED"}}, {}])
    def test_revert_settings_restores_defaults(self, config_eos_file, backup):
        """Default values of the backup supersede the config file, also if they are left out."""
        write_config_file(
            config_eos_file, {"ems": {"mode": "OPTIMIZATION"}, "elecprice": {"provider": "ElecPriceFixed"}}
        )
        assert config_eos_file.ems.mode == "OPTIMIZATION"
        self.write_backup(config_eos_file, backup)

        config_eos_file.revert_settings("backup")

        assert config_eos_file.ems.mode == "DISABLED"
        assert config_eos_file.elecprice.provider is None
        config_eos_file.to_config_file()
        config_eos_file.reset_settings()
        assert config_eos_file.ems.mode == "DISABLED"
        assert config_eos_file.elecprice.provider is None

    @pytest.mark.parametrize(
        "section, name, value, error",
        [
            ("ems", "interval", 1, "ems.interval"),
            ("optimization", "horizon_hours", -5, "optimization.horizon_hours: Input should be"),
            # Former settings
            (
                "feedintariff",
                "feedintarifffixed",
                {"feed_in_tariff_kwh": "x"},
                "feedintariff.feedintarifffixed.feed_in_tariff_kwh: The value is not valid.",
            ),
            (
                "load",
                "provider_settings",
                {"LoadImport": {"import_file_path": "/x/y.json"}},
                "load.provider_settings.LoadImport.import_file_path: Value error, .* is not a file",
            ),
        ],
    )
    def test_revert_settings_rejects_an_invalid_value(
        self, config_eos_file: ConfigEOS, section: str, name: str, value: Any, error: str
    ) -> None:
        """The error names the setting and the reason, and the settings stay in use."""
        config_eos_file.set_nested_value("general/latitude", 48.1)
        backup = {"general": {"version": __version__, "latitude": 50.0}, section: {name: value}}
        self.write_backup(config_eos_file, backup)

        with pytest.raises(ValueError, match=error):
            config_eos_file.revert_settings("backup")

        assert config_eos_file.general.latitude == 48.1

    def test_revert_settings_with_values_only_valid_together(
        self, config_eos_file: ConfigEOS
    ) -> None:
        """A value that needs one that follows in the backup is not invalid."""
        household = {
            "topology": "separate_ac",
            "inputs": [{"key": "grid", "role": "grid", "branch": "main"}],
        }
        measurement = {"household": household, "grid_import_emr_keys": ["grid"]}
        backup = {"measurement": measurement, "unknown": {"key": 1}}
        self.write_backup(config_eos_file, backup)

        config_eos_file.revert_settings("backup")

        household_in_use = config_eos_file.measurement.household
        assert household_in_use is not None
        assert household_in_use.topology == "separate_ac"

    @pytest.mark.parametrize("edited_by_hand", [False, True])
    def test_revert_settings_after_a_change_of_the_file(self, config_eos_file, edited_by_hand):
        """The file counts as it is now, not as it was when it was loaded."""
        config_eos_file.reset_settings()
        self.write_backup(config_eos_file, {})
        changed = {"ems": {"mode": "OPTIMIZATION"}, "devices": {"batteries": {"new": {}}}}
        if edited_by_hand:
            config_file_path = config_eos_file.general.config_file_path
            config_file_path.write_text(
                json.dumps({"general": {"version": __version__}, **changed}), encoding="utf-8"
            )
        else:
            config_eos_file.merge_settings_from_dict(changed)
            config_eos_file.to_config_file()

        config_eos_file.revert_settings("backup")

        assert config_eos_file.ems.mode == "DISABLED"
        assert not config_eos_file.devices.batteries

    def test_revert_settings_replaces_an_empty_value_of_the_file(self, config_eos_file):
        """A value the config file sets to null gets the default value the backup leaves out."""
        write_config_file(config_eos_file, {"general": {"version": __version__, "latitude": None}})
        assert config_eos_file.general.latitude is None
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.general.latitude == 52.52

    def test_revert_settings_keeps_a_device_of_the_environment(self, config_eos_file, monkeypatch):
        """A device of which the config file names only overridden values stays."""
        monkeypatch.setenv("EOS_DEVICES__BATTERIES__bat1__MIN_SOC_PERCENTAGE", "40")
        config_file_path = config_eos_file.general.config_file_path
        devices = {"batteries": {"bat1": {"min_soc_percentage": 20}}}
        config_file_path.write_text(
            json.dumps({"general": {"version": __version__}, "devices": devices}), encoding="utf-8"
        )
        config_eos_file.reset_settings()
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.devices.batteries["bat1"].min_soc_percentage == 40

    def test_revert_settings_compares_former_fields(self, config_eos_file, monkeypatch):
        """Former fields of the current config file count as the fields they were replaced by."""
        monkeypatch.setenv("EOS_OPTIMIZATION__HORIZON_HOURS", "30")
        monkeypatch.setenv(
            "EOS_DEVICES__BATTERIES__bat1__PROFILE_ADJUSTMENT__NOMINAL_CAPACITY_WH", "7000"
        )
        config_file_path = config_eos_file.general.config_file_path
        settings = {
            "optimization": {"genetic": {"horizon_hours": 20}},
            "devices": {"batteries": {"bat1": {"capacity_wh": 5000}}},
        }
        config_file_path.write_text(
            json.dumps({"general": {"version": __version__}, **settings}), encoding="utf-8"
        )
        config_eos_file.reset_settings()
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.horizon_hours == 30
        battery = config_eos_file.devices.batteries["bat1"]
        assert battery.profile_adjustment.nominal_capacity_wh == 7000

    @pytest.mark.parametrize(
        "optimization", [{"algorithm": "GENETIC0"}, {"hours": 30}, {"penalty": 7}]
    )
    def test_revert_settings_resets_what_former_fields_imply(self, config_eos_file, optimization):
        """E.g. GENETIC0 in the config file implies a longer measurement age."""
        default = config_eos_file.optimization.model_dump()
        write_config_file(config_eos_file, {"optimization": optimization})
        assert config_eos_file.optimization.model_dump() != default
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.model_dump() == default

    def test_revert_settings_keeps_former_fields_of_the_environment(
        self, config_eos_file, monkeypatch
    ):
        monkeypatch.setenv("EOS_OPTIMIZATION__HOURS", "36")
        write_config_file(config_eos_file, {"optimization": {"hours": 30}})
        assert config_eos_file.optimization.horizon_hours == 36
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.horizon_hours == 36

    def test_revert_settings_with_a_value_the_environment_only_implies(
        self, config_eos_file, monkeypatch
    ):
        """GENETIC0 implies a measurement age, but the one of the config file counts."""
        default = config_eos_file.optimization.measurement_max_age_seconds
        monkeypatch.setenv("EOS_OPTIMIZATION__ALGORITHM", "GENETIC0")
        write_config_file(config_eos_file, {"optimization": {"measurement_max_age_seconds": 120}})
        assert config_eos_file.optimization.measurement_max_age_seconds == 120
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.measurement_max_age_seconds == default

    def test_revert_settings_after_the_former_section_changed(self, config_eos_file, monkeypatch):
        """Saving drops GENETIC0, so the GENETIC horizon of the environment counts from then on."""
        monkeypatch.setenv("EOS_OPTIMIZATION__GENETIC__HORIZON_HOURS", "36")
        write_config_file(
            config_eos_file, {"optimization": {"algorithm": "GENETIC0", "horizon_hours": 30}}
        )
        config_eos_file.to_config_file()
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")
        reverted = config_eos_file.optimization.horizon_hours

        # The environment alone, as after a restart without the configuration file.
        write_config_file(config_eos_file, {})
        assert reverted == config_eos_file.optimization.horizon_hours == 36

    def test_revert_settings_with_an_unused_invalid_section(self, config_eos_file, monkeypatch):
        """GENETIC does not count because of the file, so its value must not stop the revert."""
        monkeypatch.setenv("EOS_OPTIMIZATION__GENETIC__PENALTIES", "not-json")
        write_config_file(
            config_eos_file, {"optimization": {"algorithm": "GENETIC0", "horizon_hours": 30}}
        )
        default = type(config_eos_file.optimization)().horizon_hours
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.horizon_hours == default

    def test_revert_settings_keeps_the_environment_beside_an_invalid_section(
        self, config_eos_file, monkeypatch
    ):
        monkeypatch.setenv("EOS_OPTIMIZATION__GENETIC__PENALTIES", "not-json")
        monkeypatch.setenv("EOS_OPTIMIZATION__HOURS", "36")
        write_config_file(config_eos_file, {"optimization": {"algorithm": "GENETIC0"}})
        assert config_eos_file.optimization.horizon_hours == 36
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.horizon_hours == 36

    def test_revert_settings_drops_file_values_beside_an_invalid_section(
        self, config_eos_file, monkeypatch
    ):
        """The former hours of the environment do not stand for other planning values."""
        default = config_eos_file.optimization.model_copy()
        monkeypatch.setenv("EOS_OPTIMIZATION__GENETIC__PENALTIES", "not-json")
        monkeypatch.setenv("EOS_OPTIMIZATION__HOURS", "36")
        write_config_file(
            config_eos_file,
            {
                "optimization": {
                    "algorithm": "GENETIC0",
                    "tail_horizon_hours": 0,
                    "terminal_value_mode": "FIXED",
                }
            },
        )
        assert config_eos_file.optimization.tail_horizon_hours == 0
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.tail_horizon_hours == default.tail_horizon_hours
        assert config_eos_file.optimization.terminal_value_mode == default.terminal_value_mode

    def test_revert_settings_after_the_file_selected_another_section(
        self, config_eos_file, monkeypatch
    ):
        """The GENETIC0 penalties of the environment only count because of the file."""
        monkeypatch.setenv("EOS_OPTIMIZATION__GENETIC0__PENALTIES", '{"ev_soc_miss": 42}')
        write_config_file(config_eos_file, {})
        default = config_eos_file.optimization.penalties["ev_soc_miss"]
        assert default != 42
        self.write_backup(config_eos_file, {})
        config_eos_file.general.config_file_path.write_text(
            json.dumps(
                {"general": {"version": __version__}, "optimization": {"algorithm": "GENETIC0"}}
            ),
            encoding="utf-8",
        )

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.penalties["ev_soc_miss"] == default

    def test_revert_settings_from_a_file_with_invalid_planning(self, config_eos_file):
        """A backup replaces a planning value that was edited to an invalid one."""
        write_config_file(config_eos_file, {"optimization": {"horizon_hours": 30}})
        self.write_backup(config_eos_file, {"optimization": {"horizon_hours": 20}})
        config_eos_file.general.config_file_path.write_text(
            json.dumps(
                {
                    "general": {"version": __version__},
                    "optimization": {"horizon_hours": -1},
                }
            ),
            encoding="utf-8",
        )

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.horizon_hours == 20

    def test_revert_settings_with_an_invalid_former_field(self, config_eos_file, monkeypatch):
        """A value the environment replaces does not hide the other settings of the file."""
        monkeypatch.setenv("EOS_OPTIMIZATION__GENETIC__WORKERS", "2")
        write_config_file(
            config_eos_file,
            {
                "optimization": {"genetic": {"workers": 0}},
                "devices": {"batteries": {"old": {}}},
            },
        )
        assert "old" in config_eos_file.devices.batteries
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert not config_eos_file.devices.batteries

    def test_revert_settings_migrates_a_former_config_file(self, config_eos_file):
        """A config file of a former version that was put in place counts as it will be loaded."""
        config_eos_file.reset_settings()
        self.write_backup(config_eos_file, {})
        config_eos_file.general.config_file_path.write_text(
            json.dumps({"general": {"version": "0.0.1"}, "ems": {"mode": "OPTIMIZATION"}}),
            encoding="utf-8",
        )

        config_eos_file.revert_settings("backup")

        assert config_eos_file.ems.mode == "DISABLED"

    def test_revert_settings_removes_devices(self, config_eos_file):
        """Devices that only the config file holds are removed, also after a change at runtime."""
        write_config_file(config_eos_file, {"devices": {"batteries": {"old": {}, "new": {}}}})
        config_eos_file.set_nested_value("devices/batteries", {"other": {}})
        self.write_backup(
            config_eos_file, {"devices": {"batteries": {"old": {"min_soc_percentage": 11}}}}
        )

        config_eos_file.revert_settings("backup")

        assert config_eos_file.devices.batteries is not None
        assert list(config_eos_file.devices.batteries) == ["old"]
        assert config_eos_file.devices.batteries["old"].min_soc_percentage == 11

    DEVICE_TIMES = {
        "electric_vehicles": {"car": {"min_soc_deadline_datetime": "2026-09-16T07:30:00"}},
        "home_appliances": {"washer": {"deadline_datetime": "2026-09-16T07:30:00"}},
    }

    @staticmethod
    def device_times(config: ConfigEOS) -> list[str]:
        """Return the times of ``DEVICE_TIMES`` in UTC."""
        vehicles, appliances = config.devices.electric_vehicles, config.devices.home_appliances
        assert vehicles and appliances
        moments = (
            vehicles["car"].min_soc_deadline_datetime,
            appliances["washer"].deadline_datetime,
        )
        return [to_datetime(m, in_timezone="UTC").format("DD HH:mm") for m in moments]

    @pytest.mark.parametrize(
        ("environment", "general", "expected"),
        [
            (None, {"timezone_override": "Asia/Tokyo"}, "15 22:30"),
            (None, {"latitude": 35.68, "longitude": 139.69}, "15 22:30"),
            (None, {}, "16 05:30"),  # the default location
            ("America/New_York", {}, "16 11:30"),
            # The backup supersedes the environment.
            ("America/New_York", {"timezone_override": "Asia/Tokyo"}, "15 22:30"),
        ],
    )
    def test_revert_reads_device_times_at_the_site_of_the_backup(
        self, config_eos_file, monkeypatch, environment, general, expected
    ):
        """Neither the location in use nor the host counts for times without timezone."""
        if environment:
            monkeypatch.setenv("EOS_GENERAL__TIMEZONE_OVERRIDE", environment)
        write_config_file(config_eos_file, {"general": {"latitude": 28.61, "longitude": 77.21}})
        version = {"version": config_eos_file.general.version}
        self.write_backup(
            config_eos_file, {"general": {**version, **general}, "devices": self.DEVICE_TIMES}
        )

        config_eos_file.revert_settings("backup")

        assert self.device_times(config_eos_file) == [expected] * 2

    @pytest.mark.parametrize(
        ("environment", "expected"), [(None, "15 22:30"), ("America/New_York", "16 11:30")]
    )
    def test_migration_of_the_file_reads_device_times_at_its_site(
        self, config_eos_file, monkeypatch, set_other_timezone, environment, expected
    ):
        """The environment overrides the file, so it does for the times in it as well."""
        set_other_timezone("UTC")
        if environment:
            monkeypatch.setenv("EOS_GENERAL__TIMEZONE_OVERRIDE", environment)
        general = {"version": "0.2.0", "timezone_override": "Asia/Tokyo"}

        write_config_file(config_eos_file, {"general": general, "devices": self.DEVICE_TIMES})

        assert config_eos_file.general.version == __version__
        assert self.device_times(config_eos_file) == [expected] * 2

    @pytest.mark.parametrize("host_timezone", ["UTC", "Asia/Tokyo"])
    @pytest.mark.parametrize("source", ["file", "backup", "update"])
    def test_device_times_without_a_site_are_utc(
        self, config_eos_file, set_other_timezone, host_timezone, source
    ):
        """A location without coordinates has no time zone; the one of the host never counts."""
        set_other_timezone(host_timezone)
        site = {"latitude": None, "longitude": None}
        if source == "update":
            config_eos_file.merge_settings_from_dict(
                {"general": site, "devices": self.DEVICE_TIMES}
            )
        else:
            settings = {"general": {"version": "0.2.0", **site}, "devices": self.DEVICE_TIMES}
            if source == "file":
                write_config_file(config_eos_file, settings)
            else:
                self.write_backup(config_eos_file, settings)
                config_eos_file.revert_settings("backup")

        assert self.device_times(config_eos_file) == ["16 07:30"] * 2

    def test_revert_settings_keeps_environment_values(self, config_eos_file, monkeypatch):
        """A value of the environment stays, also if the config file holds one below it."""
        monkeypatch.setenv("EOS_OPTIMIZATION__HORIZON_HOURS", "30")
        write_config_file(config_eos_file, {"optimization": {"horizon_hours": 20}})
        self.write_backup(config_eos_file, {})

        config_eos_file.revert_settings("backup")

        assert config_eos_file.optimization.horizon_hours == 30

    def test_config_from_env_on_first_init(self, config_eos, config_default_dirs, monkeypatch):
        """Environment variables are applied on the first configuration build."""
        config_eos.reset_instance()

        monkeypatch.setenv("EOS_CONFIG_DIR", str(config_default_dirs[0]))
        monkeypatch.setenv("EOS_SERVER__PORT", "8553")

        assert ConfigEOS().server.port == 8553


def test_credentials_are_not_logged(config_eos):
    """The trace log shows the settings, but no credentials."""
    config_eos.merge_settings_from_dict({"adapter": {"homeassistant": {"access_token": "geheim"}}})

    logged = config_eos._settings_for_log()

    assert "access_token" in logged
    assert "geheim" not in logged


class TestConfigEOSToConfigFile:

    def test_to_config_file_writes_file(self, config_eos):
        config_path = config_eos.general.config_file_path

        # Remove file to test writing
        config_path.unlink(missing_ok=True)

        config_eos.to_config_file()

        assert config_path.exists()
        assert config_path.read_text().strip().startswith("{")

    def test_to_config_file_excludes_computed_fields(self, config_eos):
        config_path = config_eos.general.config_file_path

        config_eos.to_config_file()
        data = json.loads(config_path.read_text())

        assert "timezone" not in data["general"]
        assert "data_output_path" not in data["general"]
        assert "config_folder_path" not in data["general"]
        assert "config_file_path" not in data["general"]

    def test_to_config_file_excludes_defaults(self, config_eos):
        """Ensure fields with default values are excluded when saving config."""

        # Pick fields that have defaults
        default_latitude = GeneralSettings.model_fields["latitude"].default
        default_longitude = GeneralSettings.model_fields["longitude"].default

        # Ensure fields are at default values
        config_eos.general.latitude = default_latitude
        config_eos.general.longitude = default_longitude

        # Save the config using the correct path managed by config_eos
        config_eos.to_config_file()

        # Read back JSON from the correct path
        config_file_path = config_eos.general.config_file_path
        content = json.loads(config_file_path.read_text(encoding="utf-8"))

        # Default fields should not appear
        assert "latitude" not in content["general"]
        assert "longitude" not in content["general"]

        # Non-default value should appear
        config_eos.general.latitude = 48.0
        config_eos.to_config_file()
        content = json.loads(config_file_path.read_text(encoding="utf-8"))
        assert content["general"]["latitude"] == 48.0

    def test_autosave_after_an_explicit_save(self, config_eos, monkeypatch):
        """Going back to the value of the last automatic save is a change, too."""
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")
        config_path = config_eos.general.config_file_path
        config_eos.prediction.hours = 60
        config_eos.autosave()
        config_eos.prediction.hours = 72
        config_eos.to_config_file()
        config_eos.prediction.hours = 60
        config_eos.autosave()

        assert json.loads(config_path.read_text())["prediction"]["hours"] == 60

    def test_to_config_file_excludes_none_fields(self, config_eos):
        config_eos.general.latitude = None

        config_path = config_eos.general.config_file_path
        config_eos.to_config_file()

        data = json.loads(config_path.read_text())

        assert "latitude" not in data["general"]

    def test_to_config_file_includes_version(tmp_path, config_eos):
        """Ensure general.version is always included."""
        # Save config
        config_eos.to_config_file()

        # Read back JSON
        config_file_path = config_eos.general.config_file_path
        content = json.loads(config_file_path.read_text(encoding="utf-8"))

        # Assert 'version' is included even if default
        assert content["general"]["version"] == __version__

    def test_to_config_file_roundtrip(self, config_eos):
        config_eos.merge_settings_from_dict(
            {
                "general": {"latitude": 48.0},
                "server": {"port": 9000},
            }
        )

        config_path = config_eos.general.config_file_path
        config_eos.to_config_file()

        raw_data = json.loads(config_path.read_text())
        reloaded = ConfigEOS.model_validate(raw_data)

        assert reloaded.general.latitude == 48.0
        assert reloaded.server.port == 9000


class TestMeaningfulEmptySettings:
    """Empty settings that differ from missing ones survive saving and migration."""

    @pytest.fixture(autouse=True)
    def config_mixin(self):
        """Prevent the shared ConfigMixin fixture from loading sources before each test."""

    APPLIANCES: dict[str, Any] = {
        "never": {"time_windows": {"windows": []}, "cycle_time_windows": {"windows": []}},
        "any": {},
    }
    EMPTY_SETTINGS = {
        "adapter": {"mqtt": {"solution_keys": [], "device_ids": []}},
        "database": {"autosave_interval_sec": None, "compaction_interval_sec": None},
        "measurement": {"emr_max_gap_seconds": None, "historic_hours": None},
        "server": {"trusted_hosts": [], "frame_ancestors": []},
        "thermal": {"electric_power_block_seconds": None},
    }

    @staticmethod
    def check(config: ConfigEOS) -> None:
        never = config.devices.home_appliances["never"]
        assert never.time_windows is not None
        assert never.time_windows.windows == []
        assert never.cycle_time_windows is not None
        assert config.devices.home_appliances["any"].time_windows is None
        assert config.database.autosave_interval_sec is None
        assert config.database.compaction_interval_sec is None
        assert config.measurement.emr_max_gap_seconds is None
        assert config.measurement.historic_hours is None
        assert config.adapter.mqtt.solution_keys == []
        assert config.adapter.mqtt.device_ids == []
        assert config.server.trusted_hosts == []
        assert config.server.frame_ancestors == []
        assert config.thermal.electric_power_block_seconds is None

    def test_saved_and_loaded(self, config_eos_file: ConfigEOS) -> None:
        config_eos_file.merge_settings_from_dict(
            {"devices": {"home_appliances": self.APPLIANCES}, **self.EMPTY_SETTINGS}
        )
        self.check(config_eos_file)

        config_eos_file.to_config_file()
        config_eos_file.reset_settings()

        self.check(config_eos_file)

    def test_migrated(self, config_eos_file: ConfigEOS) -> None:
        write_config_file(
            config_eos_file,
            {
                "general": {"version": "0.4.0rc5"},
                "devices": {"home_appliances": self.APPLIANCES},
                **self.EMPTY_SETTINGS,
            },
        )

        self.check(config_eos_file)

    def test_other_nulls_are_not_saved(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Only the null of `measurement.historic_hours` means something. The variable makes the
        # saved file keep its own value.
        monkeypatch.setenv("EOS_PREDICTION__HISTORIC_HOURS", "72")
        write_config_file(config_eos_file, {"prediction": {"historic_hours": None, "hours": 30}})
        config_eos_file.set_nested_value("general/latitude", None)

        saved = json.loads(config_eos_file.to_config_json())
        assert "latitude" not in saved["general"]
        assert saved["prediction"] == {"hours": 30}


class TestVehicleBatteryProfile:
    """A vehicle keeps the profile it names, also the one that is the default of a battery."""

    DEVICES: dict[str, Any] = {
        "batteries": {"house": {"battery_profile": "generic-lfp"}},
        "electric_vehicles": {
            "lfp": {"battery_profile": "generic-lfp"},
            "ev": {"battery_profile": "generic-ev"},
            "unset": {},
        },
    }

    @pytest.fixture(autouse=True)
    def config_mixin(self):
        """Prevent the shared ConfigMixin fixture from loading sources before each test."""

    @staticmethod
    def check(config: ConfigEOS) -> None:
        batteries, vehicles = config.devices.batteries, config.devices.electric_vehicles
        assert batteries is not None and vehicles is not None
        assert batteries["house"].battery_profile == "generic-lfp"
        assert {name: car.battery_profile for name, car in vehicles.items()} == {
            "lfp": "generic-lfp",
            "ev": "generic-ev",
            "unset": "generic-ev",
        }
        saved = json.loads(config.to_config_json())["devices"]["electric_vehicles"]
        assert saved["lfp"]["battery_profile"] == "generic-lfp"
        assert saved["ev"]["battery_profile"] == "generic-ev"
        assert "battery_profile" not in saved["unset"]  # It follows the vehicle default

    def test_upgraded_saved_and_restored(self, config_eos_file: ConfigEOS) -> None:
        write_config_file(config_eos_file, {"general": {"version": "0.4.2"}, "devices": self.DEVICES})
        self.check(config_eos_file)

        config_eos_file.merge_settings_from_dict(
            {"devices": {"electric_vehicles": {"lfp": {"min_soc_percentage": 20}}}}
        )
        config_eos_file.to_config_file()
        config_eos_file.reset_settings()
        self.check(config_eos_file)
        vehicles = config_eos_file.devices.electric_vehicles
        assert vehicles and vehicles["lfp"].min_soc_percentage == 20  # The change arrived

        config_eos_file.restore_settings(json.loads(config_eos_file.to_config_json()))
        self.check(config_eos_file)

    def test_added_by_one_of_its_values(self, config_eos_file: ConfigEOS) -> None:
        for path, value in (
            ("batteries/house/battery_profile", "generic-lfp"),
            ("electric_vehicles/lfp/battery_profile", "generic-lfp"),
            ("electric_vehicles/ev/battery_profile", "generic-ev"),
            ("electric_vehicles/unset/min_soc_percentage", 20),
        ):
            config_eos_file.set_nested_value(f"devices/{path}", value)
        self.check(config_eos_file)

        config_eos_file.to_config_file()
        config_eos_file.reset_settings()
        self.check(config_eos_file)


class TestSaveFailure:
    """A failed save keeps the last valid configuration file."""

    @pytest.fixture(autouse=True)
    def config_mixin(self):
        """Prevent the shared ConfigMixin fixture from loading sources before each test."""

    @pytest.fixture
    def saved(self, config_eos_file: ConfigEOS) -> tuple[ConfigEOS, Path, bytes]:
        """Configuration with an unsaved change, its file and the content of the file."""
        write_config_file(config_eos_file, {"optimization": {"horizon_hours": 20}})
        path = config_eos_file.general.config_file_path
        assert path is not None
        config_eos_file.set_nested_value("optimization/horizon_hours", 30)
        return config_eos_file, path, path.read_bytes()

    def test_failure_while_writing(self, saved, monkeypatch) -> None:
        config, path, content = saved
        monkeypatch.setattr(os, "fsync", Mock(side_effect=OSError(errno.ENOSPC, "disk full")))

        with pytest.raises(OSError, match="disk full"):
            config.to_config_file()

        assert path.read_bytes() == content
        assert not list(path.parent.glob("*.tmp"))

    @pytest.mark.parametrize("failing", ["os.replace", "tempfile.mkstemp"])
    def test_file_that_can_not_be_replaced_is_written_in_place(
        self, saved, monkeypatch, failing
    ) -> None:
        """A single-file bind mount or a file in a read-only folder is saved as before."""
        config, path, content = saved
        monkeypatch.setattr(failing, Mock(side_effect=OSError(errno.EROFS, "read-only")))

        config.to_config_file()

        assert json.loads(path.read_text(encoding="utf-8"))["optimization"]["horizon_hours"] == 30

    @pytest.mark.skipif(os.name == "nt", reason="Symbolic links and modes of POSIX systems")
    def test_link_and_permissions_are_kept(self, saved) -> None:
        config, path, _ = saved
        target = path.with_name("target.json")
        path.rename(target)
        target.chmod(0o640)
        path.symlink_to(target)

        config.to_config_file()

        assert path.is_symlink()
        assert target.stat().st_mode & 0o777 == 0o640
        assert json.loads(target.read_text(encoding="utf-8"))["optimization"]["horizon_hours"] == 30


class TestUnreadableConfigFile:
    """A configuration file that can not be loaded is never replaced by the defaults.

    EOS falls back to the default configuration if its configuration file can not be read or
    migrated. The automatic save must not write these defaults over the file of the user.
    """

    # A trailing comma - a typical manual editing error.
    UNREADABLE = (
        '{"general": {"version": "' + __version__ + '", "latitude": 48.1},\n'
        ' "server": {"port": 9999},}\n'
    ).encode("utf-8")

    @staticmethod
    def _file(general: Optional[dict[str, Any]] = None, **sections: Any) -> bytes:
        """The content of a configuration file of this version."""
        general = {"version": __version__, **(general or {})}
        return json.dumps({"general": general, **sections}).encode()

    @pytest.fixture
    def unreadable_config_file(
        self, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> Path:
        """Write an unreadable config file; get_config(init=True) starts from it."""
        uncreated_config.write_bytes(self.UNREADABLE)
        # Forget the last automatic save of another test.
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")
        return uncreated_config

    def test_autosave_keeps_unreadable_file(self, unreadable_config_file: Path) -> None:
        from akkudoktoreos.core.coreabc import get_config

        config = get_config(init=True)
        assert config.general.latitude == GeneralSettings.model_fields["latitude"].default

        config.autosave()
        config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        config.autosave()

        assert unreadable_config_file.read_bytes() == self.UNREADABLE

    def test_invalid_value_does_not_stop_the_start(
        self, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch, caplog
    ) -> None:
        """A wrong value in the file is reported like a syntax error; the file is kept."""
        from akkudoktoreos.core.coreabc import get_config

        content = json.dumps(
            {"general": {"version": __version__, "latitude": 95.0}, "server": {"port": 9999}}
        ).encode()
        uncreated_config.write_bytes(content)
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")

        config = get_config(init=True)
        assert config.server.port != 9999
        assert "general.latitude: Input should be less than or equal to 90" in caplog.text
        assert ConfigEOS.planning_block() is not None  # no plan for devices of the defaults

        config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        config.autosave()
        assert config.general.longitude == 11.5
        assert uncreated_config.read_bytes() == content

        with pytest.raises(ValidationError, match="general.latitude"):
            config.reset_settings()  # An explicit reload must not pass for a success
        assert config.general.longitude == 11.5
        assert ConfigEOS.planning_block() is not None
        config.autosave()
        assert uncreated_config.read_bytes() == content

        uncreated_config.write_bytes(content.replace(b"95.0", b"48.1"))
        config.reset_settings()
        assert config.general.latitude == 48.1
        assert ConfigEOS.planning_block() is None

    def test_autosave_keeps_file_of_failed_migration(
        self, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from akkudoktoreos.config import configmigrate
        from akkudoktoreos.core.coreabc import get_config

        content = json.dumps({"general": {"version": "0.0.0-old", "latitude": 48.1}}).encode()
        uncreated_config.write_bytes(content)
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")
        monkeypatch.setattr(
            configmigrate, "migrate_config_data", Mock(side_effect=RuntimeError("migration failed"))
        )

        config = get_config(init=True)
        config.autosave()

        assert uncreated_config.read_bytes() == content

    def test_save_keeps_copy_of_unreadable_file(self, unreadable_config_file: Path) -> None:
        """An explicit save replaces the file, but keeps a copy of it."""
        from akkudoktoreos.core.coreabc import get_config

        config = get_config(init=True)
        config.merge_settings_from_dict({"general": {"longitude": 11.5}})

        config.to_config_file()

        saved = json.loads(unreadable_config_file.read_text(encoding="utf-8"))
        assert saved["general"]["longitude"] == 11.5
        copies = list(unreadable_config_file.parent.glob("EOS.config.unreadable.*"))
        assert [copy.read_bytes() for copy in copies] == [self.UNREADABLE]

    @pytest.mark.parametrize(
        ("content", "blocked"),
        [
            (UNREADABLE, False),
            # Invalid values: one that the restore overrides, and one that it does not
            (_file(general={"latitude": 95.0}, server={"port": 9999}), True),
            (_file(prediction={"hours": "many"}, server={"port": 9999}), True),
        ],
    )
    def test_restore_replaces_file(
        self, unreadable_config_file: Path, content: bytes, blocked: bool
    ) -> None:
        """A restored configuration outlives a restart, EOS plans again and keeps the file."""
        from akkudoktoreos.core.coreabc import get_config

        unreadable_config_file.write_bytes(content)
        config = get_config(init=True)
        assert (ConfigEOS.planning_block() is not None) == blocked

        assert config.restore_settings({"general": {"latitude": 48.1}}).saved

        config.reset_settings()  # Loads the file, like a restart
        assert config.general.latitude == 48.1
        assert config.server.port != 9999
        assert ConfigEOS.planning_block() is None
        copies = list(unreadable_config_file.parent.glob("EOS.config.unreadable.*"))
        assert [copy.read_bytes() for copy in copies] == [content]

    def test_restore_over_file_that_broke_later(self, unreadable_config_file: Path) -> None:
        """The configuration in use is kept as a backup, also after a refused change."""
        from akkudoktoreos.core.coreabc import get_config

        unreadable_config_file.write_bytes(self._file(server={"port": 9999}))
        config = get_config(init=True)
        unreadable_config_file.write_bytes(self.UNREADABLE)
        with pytest.raises(ValueError, match="could not be loaded"):
            config.merge_settings_from_dict({"general": {"latitude": 47.0}})

        result = config.restore_settings({"general": {"latitude": 48.1}})
        assert result.saved

        config.reset_settings()
        assert config.general.latitude == 48.1
        assert config.server.port != 9999
        assert result.backup_id is not None
        config.revert_settings(result.backup_id)
        assert config.server.port == 9999

    def test_restore_over_an_edited_file(self, unreadable_config_file: Path) -> None:
        """The automatic save keeps an edited file, but a restore replaces the configuration."""
        from akkudoktoreos.core.coreabc import get_config

        unreadable_config_file.write_bytes(self._file(server={"port": 9999}))
        config = get_config(init=True)
        unreadable_config_file.write_bytes(self._file(server={"port": 9998}))

        assert config.restore_settings({"general": {"latitude": 48.1}}).saved
        config.autosave()

        config.reset_settings()
        assert config.general.latitude == 48.1
        assert config.server.port not in (9998, 9999)

    def test_restore_over_a_file_of_an_older_version(self, unreadable_config_file: Path) -> None:
        """The migration of the file does not replace the backup of the restore."""
        from akkudoktoreos.core.coreabc import get_config

        unreadable_config_file.write_bytes(self._file(server={"port": 9999}))
        config = get_config(init=True)
        older = b'{"general": {"version": "0.1.0"}, "server": {"port": 9998}}'
        unreadable_config_file.write_bytes(older)

        backup_id = config.restore_settings({"general": {"latitude": 48.1}}).backup_id
        assert backup_id is not None
        config.revert_settings(backup_id)
        assert config.server.port == 9999
        backups = unreadable_config_file.parent.glob("EOS.config.2*")
        assert older in [backup.read_bytes() for backup in backups]

    @pytest.mark.parametrize("loaded", [True, False])
    def test_restore_that_can_not_be_saved(
        self, unreadable_config_file: Path, monkeypatch: pytest.MonkeyPatch, loaded: bool
    ) -> None:
        """The restore says so, and a file that could not be loaded stays protected."""
        from akkudoktoreos.config import config as config_module
        from akkudoktoreos.core.coreabc import get_config

        if loaded:
            unreadable_config_file.write_bytes(self._file())
        config = get_config(init=True)
        monkeypatch.setattr(
            config_module, "write_config_file", Mock(side_effect=OSError("disk full"))
        )
        assert not config.restore_settings({"general": {"latitude": 48.1}}).saved
        assert config.general.latitude == 48.1
        monkeypatch.undo()
        config.autosave()  # Tries it again if the file could be loaded
        assert (unreadable_config_file.read_bytes() == self.UNREADABLE) != loaded

    def test_autosave_resumes_when_file_is_loaded(self, unreadable_config_file: Path) -> None:
        from akkudoktoreos.core.coreabc import get_config

        config = get_config(init=True)
        unreadable_config_file.write_text(
            json.dumps({"general": {"version": __version__, "latitude": 48.1}}), encoding="utf-8"
        )

        config.reset_settings()
        config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        config.autosave()

        saved = json.loads(unreadable_config_file.read_text(encoding="utf-8"))
        assert saved["general"]["latitude"] == 48.1
        assert saved["general"]["longitude"] == 11.5

    def test_syntax_error_after_start_keeps_running_configuration(
        self, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A file that becomes unreadable later must not replace the settings in use."""
        from akkudoktoreos.core.coreabc import get_config

        valid = json.dumps(
            {"general": {"version": __version__, "latitude": 48.1}, "server": {"port": 9999}}
        ).encode()
        uncreated_config.write_bytes(valid)
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")

        config = get_config(init=True)
        assert config.general.latitude == 48.1
        assert config.server.port == 9999

        uncreated_config.write_bytes(self.UNREADABLE)
        with pytest.raises(ValueError, match="could not be loaded"):
            config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        assert config.general.latitude == 48.1
        assert config.server.port == 9999
        assert uncreated_config.read_bytes() == self.UNREADABLE

        with pytest.raises(ValueError, match="could not be loaded"):
            config.reset_settings()
        assert config.general.latitude == 48.1
        assert config.server.port == 9999

        # A repeat attempt must not fall back to the defaults either.
        with pytest.raises(ValueError, match="could not be loaded"):
            config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        assert config.general.latitude == 48.1

        uncreated_config.write_bytes(valid)
        config.reset_settings()
        assert config.general.latitude == 48.1
        assert config.server.port == 9999

    @pytest.fixture
    def running_config(self, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch) -> ConfigEOS:
        """EOS runs with the settings of its configuration file."""
        from akkudoktoreos.core.coreabc import get_config

        general = {"version": __version__, "latitude": 48.1}
        uncreated_config.write_text(json.dumps({"general": general}))
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")
        config = get_config(init=True)
        assert config.general.latitude == 48.1
        return config

    def test_backup_can_be_restored_while_the_file_is_unreadable(
        self, running_config: ConfigEOS, uncreated_config: Path
    ) -> None:
        """Restoring a backup is a way out, so the unreadable file must not stop it."""
        general = {"version": __version__, "latitude": 47.0}
        uncreated_config.with_suffix(".good").write_text(json.dumps({"general": general}))
        general["latitude"] = 95.0
        uncreated_config.with_suffix(".invalid").write_text(json.dumps({"general": general}))
        uncreated_config.write_bytes(self.UNREADABLE)

        with pytest.raises(ValueError, match="latitude"):
            running_config.revert_settings("invalid")
        assert running_config.general.latitude == 48.1
        with pytest.raises(ValueError, match="could not be loaded"):
            running_config.reset_settings()  # The refused backup changed nothing

        running_config.revert_settings("good")
        assert running_config.general.latitude == 47.0
        running_config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        assert running_config.general.latitude == 47.0
        running_config.autosave()
        assert uncreated_config.read_bytes() == self.UNREADABLE

    def test_backup_refused_in_the_setup_keeps_the_file_in_use(
        self,
        running_config: ConfigEOS,
        uncreated_config: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        general = {"version": __version__, "latitude": 47.0}
        uncreated_config.with_suffix(".good").write_text(json.dumps({"general": general}))
        uncreated_config.write_bytes(self.UNREADABLE)
        with monkeypatch.context() as patched:
            patched.setenv("EOS_PREDICTION__HOURS", "-5")
            with pytest.raises(ValidationError, match="prediction.hours"):
                running_config.revert_settings("good")
        assert running_config.general.latitude == 48.1

        with pytest.raises(ValueError, match="could not be loaded"):
            running_config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        assert running_config.general.latitude == 48.1

    def test_a_saved_configuration_is_in_use(self, unreadable_config_file: Path) -> None:
        """EOS started without the file, but an explicit save replaced it."""
        from akkudoktoreos.core.coreabc import get_config

        config = get_config(init=True)
        config.merge_settings_from_dict({"general": {"latitude": 47.0}})
        config.to_config_file()
        unreadable_config_file.write_bytes(self.UNREADABLE)
        with pytest.raises(ValueError, match="could not be loaded"):
            config.reset_settings()
        assert config.general.latitude == 47.0

        general = {"version": __version__, "latitude": 95.0}
        unreadable_config_file.write_text(json.dumps({"general": general, "server": {"port": 1}}))
        with pytest.raises(ValidationError, match="server.port"):
            config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        assert ConfigEOS.planning_block() is None

    def test_invalid_value_after_a_syntax_error_keeps_running_configuration(
        self, running_config: ConfigEOS, uncreated_config: Path
    ) -> None:
        """The syntax is corrected, but a value is still wrong."""
        uncreated_config.write_bytes(self.UNREADABLE)
        with pytest.raises(ValueError, match="could not be loaded"):
            running_config.merge_settings_from_dict({"general": {"longitude": 11.5}})

        general = {"version": __version__, "latitude": 95.0}
        uncreated_config.write_text(json.dumps({"general": general}))
        with pytest.raises(ValidationError, match="general.latitude"):
            running_config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        with pytest.raises(ValidationError, match="general.latitude"):
            running_config.reset_settings()
        assert running_config.general.latitude == 48.1
        assert ConfigEOS.planning_block() is None

    def test_failed_migration_after_start_keeps_planning(
        self, running_config: ConfigEOS, uncreated_config: Path
    ) -> None:
        """The running configuration is valid, so EOS goes on planning with it."""
        inverter = {"device_id": "inverter1", "max_grid_import_power_w": 0}  # Not migratable
        uncreated_config.write_text(json.dumps({"devices": {"inverters": {"inverter1": inverter}}}))
        with pytest.raises(ValueError, match="could not be migrated"):
            running_config.merge_settings_from_dict({"general": {"longitude": 11.5}})
        assert running_config.general.latitude == 48.1
        assert ConfigEOS.planning_block() is None

    def test_rest_answers_400_for_a_syntax_error_after_start(
        self, running_config: ConfigEOS, uncreated_config: Path
    ) -> None:
        from fastapi.testclient import TestClient

        from akkudoktoreos.server.eos import app

        client = TestClient(app)
        uncreated_config.write_bytes(self.UNREADABLE)
        for answer in (
            client.put("/v1/config", json={"general": {"longitude": 11.5}}),
            client.post("/v1/config/reset"),
        ):
            assert answer.status_code == 400
            assert "could not be loaded" in answer.json()["detail"]
            assert client.get("/v1/config").json()["general"]["latitude"] == 48.1


class TestEditedConfigFile:
    """The automatic save does not replace a configuration file that was edited since it was read."""

    @pytest.fixture
    def running_config(
        self, uncreated_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> tuple[ConfigEOS, Path]:
        """Start from a configuration file and change a setting, which is not saved yet."""
        from akkudoktoreos.core.coreabc import get_config

        uncreated_config.write_bytes(self.content(latitude=50.0))
        # Forget the last automatic save and the last warning of another test.
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")
        monkeypatch.setattr(ConfigEOS, "_config_not_saved", None)
        config = get_config(init=True)
        config.set_nested_value("general/longitude", 11.5)
        return config, uncreated_config

    @staticmethod
    def content(latitude: float, **sections: Any) -> bytes:
        """Return the content of a configuration file."""
        general = {"version": __version__, "latitude": latitude}
        return json.dumps({"general": general, **sections}).encode()

    def test_autosave_keeps_file_of_refused_reset(
        self, running_config: tuple[ConfigEOS, Path], caplog: pytest.LogCaptureFixture
    ) -> None:
        config, config_file = running_config
        edited = self.content(latitude=41.0, prediction={"hours": -5})
        config_file.write_bytes(edited)
        with pytest.raises(ValidationError, match="prediction.hours"):
            config.reset_settings()

        config.autosave()
        assert "was changed since EOS last read or saved it" in caplog.text
        caplog.clear()
        config.autosave()

        assert config_file.read_bytes() == edited
        assert "was changed" not in caplog.text  # Not again at every interval
        config_file.write_bytes(self.content(latitude=42.0))
        config.autosave()
        assert "was changed" in caplog.text  # Another edit

    def test_autosave_resumes_when_edited_file_is_loaded(
        self, running_config: tuple[ConfigEOS, Path]
    ) -> None:
        config, config_file = running_config
        edited = self.content(latitude=41.0)
        config_file.write_bytes(edited)
        # Tries the settings with the edited file, but does not load it.
        config.set_nested_value("devices/batteries", {"battery": {}})
        config.autosave()
        assert config_file.read_bytes() == edited

        config.merge_settings_from_dict({"prediction": {"hours": 30}})
        config.autosave()
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        assert saved["general"]["latitude"] == 41.0
        assert saved["general"]["longitude"] == 11.5
        assert saved["prediction"]["hours"] == 30

        config.set_nested_value("prediction/hours", 36)
        config.autosave()  # The own save is no edit
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        assert saved["prediction"]["hours"] == 36

        saved["prediction"]["hours"] = 24
        config_file.write_text(json.dumps(saved), encoding="utf-8")
        config.reset_settings()
        config.set_nested_value("prediction/hours", 36)
        config.autosave()  # Saved before the edit, but the file holds the edit now
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        assert saved["prediction"]["hours"] == 36

    def test_save_keeps_copy_of_edited_file_with_syntax_error(
        self, running_config: tuple[ConfigEOS, Path]
    ) -> None:
        config, config_file = running_config
        broken = b'{"general": {"latitude": 41.0,,}'
        config_file.write_bytes(broken)

        config.to_config_file()  # EOS did not try to load the file before

        copies = list(config_file.parent.glob("*.unreadable.*"))
        assert [copy.read_bytes() for copy in copies] == [broken]
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        assert saved["general"]["longitude"] == 11.5
        config.to_config_file()  # The own save is readable
        assert list(config_file.parent.glob("*.unreadable.*")) == copies

    def test_autosave_goes_on_if_the_file_holds_the_same_data(
        self, running_config: tuple[ConfigEOS, Path]
    ) -> None:
        """An editor may add a line break at the end, or change the line ends."""
        config, config_file = running_config
        config.autosave()
        config_file.write_bytes(config_file.read_bytes().replace(b"\n", b"\r\n") + b"\n")

        config.set_nested_value("prediction/hours", 36)
        config.autosave()
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        assert saved["prediction"]["hours"] == 36

    def test_autosave_warns_after_a_refused_syntax_error(
        self, running_config: tuple[ConfigEOS, Path], caplog: pytest.LogCaptureFixture
    ) -> None:
        """Settings changed after the refused load are lost at a restart, so the log says so."""
        config, config_file = running_config
        config.autosave()
        original = config_file.read_bytes()
        config_file.write_bytes(TestUnreadableConfigFile.UNREADABLE)
        with pytest.raises(ValueError, match="could not be loaded"):
            config.merge_settings_from_dict({"prediction": {"hours": 30}})

        config.set_nested_value("prediction/hours", 36)
        config.autosave()
        assert config_file.read_bytes() == TestUnreadableConfigFile.UNREADABLE
        assert "is not saved automatically" in caplog.text

        # Undone: saved again, without a copy or a warning. The same edit then warns again.
        caplog.clear()
        config_file.write_bytes(original)
        config.autosave()
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        assert saved["prediction"]["hours"] == 36
        assert "is not saved automatically" not in caplog.text
        assert not list(config_file.parent.glob("*.unreadable.*"))
        config.set_nested_value("prediction/hours", 30)
        config.autosave()
        config.set_nested_value("prediction/hours", 36)
        config_file.write_bytes(TestUnreadableConfigFile.UNREADABLE)
        config.autosave()
        assert "is not saved automatically" in caplog.text

    def test_save_replaces_a_file_without_read_permission(
        self, running_config: tuple[ConfigEOS, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config, config_file = running_config
        with monkeypatch.context() as patched:
            patched.setattr(Path, "read_bytes", Mock(side_effect=PermissionError("no access")))
            config.to_config_file()
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        assert saved["general"]["longitude"] == 11.5

    def test_autosave_replaces_the_file_eos_created(
        self,
        running_config: tuple[ConfigEOS, Path],
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A minimum file, also one of EOSdash, or a part of a failed save is no edit."""
        config, config_file = running_config
        config.autosave()
        config_file.unlink()
        write_text = Path.write_text

        def disk_full(path: Path, data: str, **kwargs: Any) -> int:
            write_text(path, data[:20], **kwargs)
            raise OSError("No space left on device")

        config.set_nested_value("prediction/hours", 36)
        with monkeypatch.context() as patched:
            patched.setattr(Path, "write_text", disk_full)
            with pytest.raises(OSError, match="No space"):
                config.autosave()
        assert not config_file.exists()

        # Tries the settings, which creates the minimum file.
        config.set_nested_value("devices/batteries", {"battery": {}})
        assert config_file.exists()
        config.autosave()
        saved = json.loads(config_file.read_text(encoding="utf-8"))
        assert saved["general"]["longitude"] == 11.5
        assert saved["prediction"]["hours"] == 36

        # Created by EOSdash, while the settings did not change since the last save.
        config_file.write_text(MINIMUM_CONFIG_CONTENT, encoding="utf-8")
        config.autosave()
        assert json.loads(config_file.read_text(encoding="utf-8")) == saved

        # Written by the user to go back to the defaults: an edit, although the data is the same.
        edited = json.dumps({"general": {"version": __version__}}).encode()
        config_file.write_bytes(edited)
        config.autosave()
        assert config_file.read_bytes() == edited
        config.set_nested_value("prediction/hours", 30)
        config.autosave()
        assert config_file.read_bytes() == edited
        assert "was changed since EOS last read or saved it" in caplog.text

    def test_failed_save_keeps_a_symbolic_link(
        self, running_config: tuple[ConfigEOS, Path], tmp_path: Path
    ) -> None:
        """The folder a link points to may be missing for a while, e.g. on a network drive."""
        config, config_file = running_config
        config_file.unlink()
        target = tmp_path / "share" / "EOS.config.json"
        try:
            config_file.symlink_to(target)
        except OSError:
            pytest.skip("Symbolic links are not permitted.")
        with pytest.raises(OSError):
            config.autosave()
        assert config_file.is_symlink()

        target.parent.mkdir()
        config.autosave()
        saved = json.loads(target.read_text(encoding="utf-8"))
        assert saved["general"]["longitude"] == 11.5


class TestConfigFileSources:
    """The configuration file holds its own content and the changes made at runtime.

    Values that only come from the environment or the command line, e.g. a token passed to a
    container as environment variable, are not written to the file.
    """

    TOKEN = "test-token"

    @pytest.fixture(autouse=True)
    def config_mixin(self) -> None:
        """Let config_eos_file create the configuration, without the ConfigMixin patch."""

    @staticmethod
    def saved_config(config: ConfigEOS) -> dict[str, Any]:
        """Save the configuration and return the content of the configuration file."""
        config.to_config_file()
        config_file_path = config.general.config_file_path
        assert config_file_path is not None
        return json.loads(config_file_path.read_text(encoding="utf-8"))

    def test_autosave_leaves_environment_value_out(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EOS_ELECPRICE__TIBBER__ACCESS_TOKEN", self.TOKEN)
        config_eos_file.reset_settings()
        assert config_eos_file.elecprice.tibber.access_token == self.TOKEN
        monkeypatch.setattr(ConfigEOS, "_config_autosave", "")

        config_eos_file.autosave()

        config_file_path = config_eos_file.general.config_file_path
        assert config_file_path is not None
        assert self.TOKEN not in config_file_path.read_text(encoding="utf-8")

    def test_save_keeps_file_value_shadowed_by_environment(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_config_file(config_eos_file, {"server": {"port": 9000}})
        monkeypatch.setenv("EOS_SERVER__PORT", "9500")
        config_eos_file.reset_settings()
        assert config_eos_file.server.port == 9500

        assert self.saved_config(config_eos_file)["server"]["port"] == 9000

        monkeypatch.delenv("EOS_SERVER__PORT")
        config_eos_file.reset_settings()
        assert config_eos_file.server.port == 9000

    def test_save_leaves_command_line_value_out(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("sys.argv", ["eos.py", "--port", "9002"])
        config_eos_file.reset_settings()
        assert config_eos_file.server.port == 9002

        assert "port" not in self.saved_config(config_eos_file).get("server", {})

    @pytest.mark.parametrize(
        "module, prefix",
        [("eos", ""), ("eosdash", "eosdash_")],
    )
    def test_command_line_address_belongs_to_started_module(
        self,
        config_eos_file: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
        module: str,
        prefix: str,
    ) -> None:
        """The module name decides, not a directory that has "dash" in its name."""
        path = f"/opt/eos-eosdash-speed/server/{module}.py"
        monkeypatch.setattr("sys.argv", [path, "--host", "127.0.0.9", "--port", "9002"])
        config_eos_file.reset_settings()

        server = config_eos_file.server.model_dump(include=config_eos_file.server.model_fields_set)
        assert server == {f"{prefix}host": "127.0.0.9", f"{prefix}port": 9002}

    def test_save_keeps_runtime_change_of_environment_value(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EOS_SERVER__PORT", "9500")
        config_eos_file.reset_settings()

        config_eos_file.set_nested_value("server/port", 9600)

        assert self.saved_config(config_eos_file)["server"]["port"] == 9600

    def test_settings_update_takes_no_environment_values(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Settings given e.g. by PUT /v1/config hold only the given values."""
        monkeypatch.setenv("EOS_ELECPRICE__TIBBER__ACCESS_TOKEN", self.TOKEN)
        config_eos_file.reset_settings()

        config_eos_file.merge_settings(SettingsEOS.model_validate({"general": {"latitude": 50.0}}))

        saved = self.saved_config(config_eos_file)
        assert saved["general"]["latitude"] == 50.0
        assert self.TOKEN not in json.dumps(saved)

    def test_save_keeps_changes_next_to_environment_values(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EOS_SERVER__PORT", "9500")
        config_eos_file.reset_settings()

        config_eos_file.server.eosdash_port = 9700

        saved = self.saved_config(config_eos_file)
        assert saved["server"] == {"eosdash_port": 9700}

    def test_save_keeps_init_values_next_to_environment_values(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EOS_SERVER__PORT", "9500")

        config_eos_file._setup(server={"eosdash_port": 9700})

        assert self.saved_config(config_eos_file)["server"] == {"eosdash_port": 9700}

    def test_save_leaves_section_from_environment_out(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A section only the environment sets is left out with the values derived from it."""
        monkeypatch.setenv("EOS_DEVICES__BATTERIES__HOUSE__MIN_SOC_PERCENTAGE", "20")
        config_eos_file.reset_settings()
        assert config_eos_file.devices.batteries is not None
        assert config_eos_file.devices.batteries["house"].device_id == "house"

        assert "devices" not in self.saved_config(config_eos_file)

    def test_save_keeps_value_changed_after_setup(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A value changed in place, e.g. a list extended by an adapter, is saved."""
        monkeypatch.setenv("EOS_MEASUREMENT__LOAD_EMR_KEYS", '["env_meter"]')
        config_eos_file.reset_settings()

        config_eos_file.measurement.load_emr_keys = ["env_meter", "adapter_meter"]

        saved = self.saved_config(config_eos_file)
        assert saved["measurement"]["load_emr_keys"] == ["env_meter", "adapter_meter"]

    def test_save_keeps_collection_cleared_at_runtime(
        self, config_eos_file: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_config_file(
            config_eos_file,
            {"devices": {"batteries": {"house": {"device_id": "house", "min_soc_percentage": 10}}}},
        )
        monkeypatch.setenv("EOS_DEVICES__BATTERIES__HOUSE__MIN_SOC_PERCENTAGE", "20")
        config_eos_file.reset_settings()
        assert config_eos_file.devices.batteries is not None
        assert config_eos_file.devices.batteries["house"].min_soc_percentage == 20

        config_eos_file.set_nested_value("devices/batteries", {})

        assert "batteries" not in self.saved_config(config_eos_file).get("devices", {})


class TestDeviceSettings:
    def test_device_map_supplies_stable_identity(self):
        raw = {"batteries": {"house": {"profile_adjustment": {"nominal_capacity_wh": 12000}}}}
        a = DevicesCommonSettings.model_validate(raw)
        b = DevicesCommonSettings.model_validate(raw)
        assert a.batteries is not None and b.batteries is not None
        assert a.batteries["house"].device_id == b.batteries["house"].device_id == "house"
        assert "house-soc-factor" in a.measurement_keys

    def test_device_map_rejects_conflicting_identity(self):
        with pytest.raises(ValidationError, match="device_id"):
            DevicesCommonSettings.model_validate({"batteries": {"house": {"device_id": "other"}}})

    def test_check_device_profiles_names_unresolvable_devices(self, config_eos):
        # generic-lfp provides no capacity: the house battery lacks it, the car has it.
        devices = DevicesCommonSettings.model_validate(
            {
                "batteries": {"house": {}},
                "electric_vehicles": {
                    "car": {
                        "profile_adjustment": {
                            "nominal_capacity_wh": 60000,
                            "max_charge_power_w": 11000,
                        }
                    }
                },
            }
        )
        errors, warnings = devices.check_device_profiles()
        assert len(errors) == 1
        assert "Battery 'house'" in errors[0]
        assert warnings == []

    def test_check_device_profiles_warns_about_generic_power_limit(self, config_eos):
        # Packaged generic-lfp (1 C charge, 0.5 C discharge) and generic-ev (1 C charge, 0 C).
        devices = DevicesCommonSettings.model_validate(
            {
                "batteries": {
                    "large": {"profile_adjustment": {"nominal_capacity_wh": 20000}},
                    "explicit": {
                        "profile_adjustment": {
                            "nominal_capacity_wh": 20000,
                            "max_charge_power_w": 10000,
                            "max_discharge_power_w": 10000,
                        }
                    },
                    "small": {"profile_adjustment": {"nominal_capacity_wh": 4000}},
                },
                "electric_vehicles": {
                    "car": {"profile_adjustment": {"nominal_capacity_wh": 60000}},
                    # This profile allows discharging, but EOS never discharges a vehicle.
                    "lfp-car": {
                        "battery_profile": "generic-lfp",
                        "profile_adjustment": {
                            "nominal_capacity_wh": 60000,
                            "max_charge_power_w": 11000,
                        },
                    },
                },
            }
        )
        errors, warnings = devices.check_device_profiles()
        assert errors == []
        assert len(warnings) == 3
        assert any(
            "Battery 'large'" in w
            and "profile_adjustment.max_charge_power_w" in w
            and "allows 20000.0 W" in w
            and "at most 20000.0 W." in w
            for w in warnings
        )
        assert any(
            "Battery 'large'" in w
            and "profile_adjustment.max_discharge_power_w" in w
            and "at most 10000.0 W." in w
            for w in warnings
        )
        assert any(
            "Battery 'car'" in w and "profile_adjustment.max_charge_power_w" in w for w in warnings
        )
        assert not any("Battery 'explicit'" in w or "Battery 'small'" in w for w in warnings)
        assert devices.batteries is not None and devices.electric_vehicles is not None
        assert devices.batteries["large"].effective_max_charge_power_w == pytest.approx(5000.0)
        assert devices.batteries["large"].effective_max_discharge_power_w == pytest.approx(5000.0)
        assert devices.batteries["explicit"].effective_max_charge_power_w == pytest.approx(10000.0)
        assert devices.batteries["explicit"].effective_max_discharge_power_w == pytest.approx(
            10000.0
        )
        assert devices.electric_vehicles["car"].effective_max_charge_power_w == pytest.approx(
            5000.0
        )

    def test_check_device_profiles_generic_lfp_6kwh_limit_advice(self, config_eos):
        devices = DevicesCommonSettings.model_validate(
            {
                "batteries": {
                    "unset": {"profile_adjustment": {"nominal_capacity_wh": 6000}},
                    "capped": {
                        "profile_adjustment": {
                            "nominal_capacity_wh": 6000,
                            "max_charge_power_w": 6000,
                        }
                    },
                }
            }
        )
        errors, warnings = devices.check_device_profiles()
        assert errors == []
        assert len(warnings) == 1
        assert "Battery 'unset'" in warnings[0]
        assert "at most 6000.0 W." in warnings[0]

    def test_check_device_profiles_covers_inverters(self, config_eos):
        # generic-hybrid provides no nominal power.
        devices = DevicesCommonSettings.model_validate(
            {
                "inverters": {
                    "inv1": {},
                    "inv2": {"profile_adjustment": {"nominal_power_w": 5000, "max_power_w": 8000}},
                }
            }
        )
        errors, warnings = devices.check_device_profiles()
        assert len(errors) == 1 and "Inverter 'inv1'" in errors[0]
        assert len(warnings) == 1 and "Inverter 'inv2'" in warnings[0]

    def test_config_logs_device_profile_problems_once(self, config_eos, monkeypatch):
        from loguru import logger

        monkeypatch.setattr(ConfigEOS, "_device_profile_problems", ((), ()))
        messages: list[str] = []
        sink_id = logger.add(
            lambda message: messages.append(message.record["message"]), level="WARNING"
        )
        try:
            config_eos.merge_settings_from_dict({"devices": {"batteries": {"house": {}}}})
            config_eos.merge_settings_from_dict({"devices": {"max_batteries": 1}})
            unresolvable = [m for m in messages if "Battery 'house'" in m]
            # Logged on the change only, not again on the unrelated update.
            assert len(unresolvable) == 1

            messages.clear()
            config_eos.set_nested_value(
                "devices/batteries/house/profile_adjustment/nominal_capacity_wh", 10000
            )
            # Capacity resolves the error; the 5000 W default still lowers 10 kW charging.
            default_limit = [m for m in messages if "Battery 'house'" in m]
            assert len(default_limit) == 1
            assert "profile_adjustment.max_charge_power_w" in default_limit[0]

            messages.clear()
            config_eos.set_nested_value(
                "devices/batteries/house/profile_adjustment/max_charge_power_w", 10000
            )
            assert not [m for m in messages if "Battery 'house'" in m]
            assert ConfigEOS._device_profile_problems == ((), ())
        finally:
            logger.remove(sink_id)


class TestAdaptivePVDatabaseWarning:
    """Warnings when adaptive PV learning runs without a persistent database."""

    def test_config_logs_adaptive_pv_database_warning_once(self, config_eos, monkeypatch):
        from loguru import logger

        monkeypatch.setattr(ConfigEOS, "_adaptive_pv_database_warning", ())
        messages: list[str] = []
        sink_id = logger.add(
            lambda message: messages.append(message.record["message"]), level="WARNING"
        )
        try:
            config_eos.merge_settings_from_dict(
                {
                    "pvforecast": {"provider": "PVForecastAdaptiveAkkudoktor"},
                    "database": {"provider": None},
                }
            )
            adaptive = [m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]
            assert len(adaptive) == 1
            assert "database.provider" in adaptive[0]
            assert "future learning" in adaptive[0]
            assert "in-memory learning is lost when switching" in adaptive[0]

            config_eos.merge_settings_from_dict({"prediction": {"hours": 72}})
            config_eos.set_nested_value("database/provider", "NoDB")
            assert len([m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]) == 1

            messages.clear()
            config_eos.log_adaptive_pv_database_warning(force=True)
            assert len([m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]) == 1

            messages.clear()
            config_eos.merge_settings_from_dict({"database": {"provider": "SQLite"}})
            assert not [m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]
            assert ConfigEOS._adaptive_pv_database_warning == ()

            config_eos.set_nested_value("database/provider", "NoDB")
            assert len([m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]) == 1
        finally:
            logger.remove(sink_id)

    def test_only_the_eos_server_logs_adaptive_pv_database_warning(self, config_eos, monkeypatch):
        """EOSdash resets its own configuration at the start, and must not repeat the warning."""
        from loguru import logger

        from akkudoktoreos.server import eos

        monkeypatch.setattr(ConfigEOS, "_adaptive_pv_database_warning", None)
        monkeypatch.setattr(eos, "logger", SimpleNamespace(remove=lambda: None))
        monkeypatch.setattr(eos, "logging_track_config", lambda *args: None)
        messages: list[str] = []
        sink_id = logger.add(
            lambda message: messages.append(message.record["message"]), level="WARNING"
        )
        try:
            config_eos.merge_settings_from_dict(
                {"pvforecast": {"provider": "PVForecastAdaptiveAkkudoktor"}}
            )
            config_eos.set_nested_value("database/provider", "NoDB")
            assert not [m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]

            eos.setup_eos_config(config_eos)
            assert len([m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]) == 1
        finally:
            logger.remove(sink_id)

    @pytest.mark.parametrize("reload", [False, True], ids=["no-reload", "reload"])
    def test_reload_mode_warns_only_in_serving_worker(self, config_eos, monkeypatch, reload):
        """With server.reload, run_eos() stays silent and the worker warns once in lifespan."""
        import asyncio

        from loguru import logger

        from akkudoktoreos.server import eos

        async def noop_async(*args, **kwargs):
            return None

        class StubRetentionManager:
            def __init__(self, *args, **kwargs):
                pass

            def register(self, *args, **kwargs):
                pass

            async def run(self, *args, **kwargs):
                return None

        class StubMdnsAnnouncement:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                pass

            async def stop(self):
                return None

        monkeypatch.setattr(ConfigEOS, "_adaptive_pv_database_warning", None)
        config_eos.merge_settings_from_dict(
            {
                "pvforecast": {"provider": "PVForecastAdaptiveAkkudoktor"},
                "database": {"provider": "NoDB"},
                "server": {"reload": reload},
            }
        )
        monkeypatch.setattr(
            eos,
            "logger",
            SimpleNamespace(
                remove=lambda: None,
                info=lambda *a, **k: None,
                warning=lambda *a, **k: None,
                exception=lambda *a, **k: None,
            ),
        )
        monkeypatch.setattr(eos, "logging_until_configured", lambda: None)
        monkeypatch.setattr(eos, "logging_track_config", lambda *args: None)
        monkeypatch.setattr(eos, "load_secret_files", lambda: [])
        monkeypatch.setattr(eos, "load_addon_options", lambda: [])
        monkeypatch.setattr(eos, "get_config", lambda init=False: config_eos)
        monkeypatch.setattr(eos, "cli_parse_args", lambda: (SimpleNamespace(), []))
        monkeypatch.setattr(eos, "fix_data_directories_permissions", lambda run_as_user: None)
        monkeypatch.setattr(eos, "switch_user", lambda run_as_user: None)
        monkeypatch.setattr(eos, "publish_port", lambda port: None)
        monkeypatch.setattr(eos, "singletons_init", lambda: None)
        monkeypatch.setattr(eos, "wait_for_port_free", lambda *args, **kwargs: None)
        monkeypatch.setattr(eos, "end_main_process_on_stop", lambda: None)
        reload_flags: list[bool] = []
        monkeypatch.setattr(
            eos.uvicorn, "run", lambda *args, **kwargs: reload_flags.append(kwargs["reload"])
        )
        monkeypatch.setattr(eos, "config_initialized", lambda: not reload)
        monkeypatch.setattr(eos, "set_cache_folder", lambda path: None)
        monkeypatch.setattr(eos, "load_eos_state", noop_async)
        monkeypatch.setattr(eos, "save_eos_state", noop_async)
        monkeypatch.setattr(eos, "stop_eosdash", noop_async)
        monkeypatch.setattr(eos, "restart_in_place", lambda: None)
        monkeypatch.setattr(eos, "RetentionManager", StubRetentionManager)
        monkeypatch.setattr(eos, "MdnsAnnouncement", StubMdnsAnnouncement)

        messages: list[str] = []
        sink_id = logger.add(
            lambda message: messages.append(message.record["message"]), level="WARNING"
        )
        try:
            eos.run_eos()
            assert reload_flags == [reload]
            adaptive = [m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]
            if reload:
                assert adaptive == []
                assert ConfigEOS._adaptive_pv_database_warning is None
            else:
                assert len(adaptive) == 1
                assert ConfigEOS._adaptive_pv_database_warning is not None

            async def enter_lifespan():
                async with eos.lifespan(eos.app):
                    pass

            asyncio.run(enter_lifespan())
            adaptive = [m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]
            assert len(adaptive) == 1
            assert "future learning" in adaptive[0]
            assert "in-memory learning is lost when switching" in adaptive[0]
        finally:
            logger.remove(sink_id)

    def test_reset_and_revert_update_adaptive_pv_database_warning(self, config_eos, monkeypatch):
        from loguru import logger

        monkeypatch.setattr(ConfigEOS, "_adaptive_pv_database_warning", ())
        cfg_file = config_eos.general.config_file_path
        assert cfg_file is not None
        payload = {
            "general": {"version": __version__},
            "pvforecast": {"provider": "PVForecastAdaptiveAkkudoktor"},
            "database": {"provider": "NoDB"},
        }
        cfg_file.write_text(json.dumps(payload), encoding="utf-8")
        backup_file = cfg_file.with_suffix(".bak_adaptive")
        backup_file.write_text(json.dumps(payload), encoding="utf-8")
        messages: list[str] = []
        sink_id = logger.add(
            lambda message: messages.append(message.record["message"]), level="WARNING"
        )
        try:
            config_eos.reset_settings()
            assert len([m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]) == 1

            cfg_file.write_text(
                json.dumps(
                    {
                        "general": {"version": __version__},
                        "pvforecast": {"provider": "PVForecastAkkudoktor"},
                        "database": {"provider": "SQLite"},
                    }
                ),
                encoding="utf-8",
            )
            messages.clear()
            config_eos.reset_settings()
            assert ConfigEOS._adaptive_pv_database_warning == ()

            config_eos.revert_settings("bak_adaptive")
            assert len([m for m in messages if "PVForecastAdaptiveAkkudoktor" in m]) == 1
        finally:
            logger.remove(sink_id)


class TestConfigProviderValidation:
    """Provider ids are validated while the configuration is created."""

    def test_config_with_providers_is_created_before_the_prediction(
        self, uncreated_config, monkeypatch
    ):
        """No prediction instance exists yet while the configuration is created."""
        from akkudoktoreos.core import coreabc
        from akkudoktoreos.core.version import __version__

        providers = {
            "weather": {"provider": "OpenMeteo"},
            "load": {"provider": "LoadAkkudoktorAdjusted"},
            "pvforecast": {"provider": "PVForecastPVLib"},
            "elecprice": {"provider": "ElecPriceEnergyCharts"},
            "feedintariff": {"provider": "FeedInTariffFixed"},
            "elecfee": {"provider": "ElecFeeFixed"},
        }
        # A current version: the file is validated as is, without migration.
        uncreated_config.write_text(json.dumps({"general": {"version": __version__}, **providers}))
        monkeypatch.setattr(coreabc, "_prediction_eos", None)
        # Outside of documentation mode get_prediction() does not create the
        # prediction instance on access.
        monkeypatch.setattr(ConfigEOS, "documentation_mode", classmethod(lambda cls: False))

        config = coreabc.get_config(init=True)

        for section, value in providers.items():
            assert getattr(config, section).provider == value["provider"]


class TestRetiredHeatSourceSettings:
    """A configuration with the retired staged-model fields of a heat source loads without them."""

    OLD_SOURCE = {
        "device_id": "hp",
        "kind": "electric_room",
        "max_electric_power_w": 2300,
        "stages": 5,
        "min_run_seconds": 3600,
        "min_pause_seconds": 1800,
        "comfort_penalty_eur_per_kh": 80.0,
    }

    def _check(self, config) -> None:
        source = config.devices.heat_sources["hp"]
        assert source.max_electric_power_w == 2300
        assert source.comfort_penalty_eur_per_kh == 80.0
        assert not {"stages", "min_run_seconds", "min_pause_seconds"} & set(source.model_dump())

    def test_the_current_version_loads_without_migration(self, uncreated_config):
        """The version is pinned on the plant: no migration runs, the fields are dropped on load."""
        from akkudoktoreos.core import coreabc
        from akkudoktoreos.core.version import __version__

        data = {"general": {"version": __version__}, "devices": {"heat_sources": {"hp": self.OLD_SOURCE}}}
        uncreated_config.write_text(json.dumps(data))
        self._check(coreabc.get_config(init=True))
        assert json.loads(uncreated_config.read_text()) == data  # the file itself is not touched

    def test_an_older_version_is_migrated(self, uncreated_config):
        """A migration (version change) keeps every other setting and leaves the fields out."""
        from akkudoktoreos.core import coreabc

        data = {"general": {"version": "0.0.1"}, "devices": {"heat_sources": {"hp": self.OLD_SOURCE}}}
        uncreated_config.write_text(json.dumps(data))
        self._check(coreabc.get_config(init=True))
        written = json.loads(uncreated_config.read_text())["devices"]["heat_sources"]["hp"]
        assert "stages" not in written and "min_run_seconds" not in written
        assert written["max_electric_power_w"] == 2300 and written["comfort_penalty_eur_per_kh"] == 80.0


class TestRetiredInverterSettings:
    """A configuration with the unused inverter fields of the former optimizer still loads."""

    OLD_INVERTER = {
        "device_id": "inv",
        "battery_id": "bat",
        "off_state_power_consumption_w": 5.0,
        "on_state_power_consumption_w": 10.0,
        "pv_to_ac_efficiency": 0.97,
        "pv_to_battery_efficiency": 0.98,
        "pv_max_power_w": 8000.0,
        "pv_min_power_w": 50.0,
        "pv_power_w_key": "pvforecast_dc_power_w",
        "battery_capacity_wh": 10000.0,
        "battery_charge_rates": [0.5, 1.0],
        "battery_min_charge_rate": 0.1,
        "battery_max_charge_rate": 0.5,
        "battery_min_discharge_rate": 0.1,
        "battery_max_discharge_rate": 0.5,
        "battery_min_soc_factor": 0.1,
        "battery_max_soc_factor": 0.9,
        "battery_initial_soc_factor_key": "bat_soc",
        "battery_lcos_amt_kwh": 0.05,
        "battery_discharge_reward_amt_kwh": 0.17,
        "profile_adjustment": {"nominal_power_w": 10000},
    }

    def _check(self, config) -> None:
        inverter = config.devices.inverters["inv"]
        assert inverter.battery_id == "bat"
        assert not {k for k in self.OLD_INVERTER if k not in ("device_id", "battery_id", "profile_adjustment")} & set(
            type(inverter).model_fields
        )

    def test_the_current_version_loads_without_migration(self, uncreated_config):
        from akkudoktoreos.core import coreabc
        from akkudoktoreos.core.version import __version__

        data = {"general": {"version": __version__}, "devices": {"inverters": {"inv": self.OLD_INVERTER}}}
        uncreated_config.write_text(json.dumps(data))
        self._check(coreabc.get_config(init=True))

    def test_an_older_version_is_migrated(self, uncreated_config):
        from akkudoktoreos.core import coreabc

        data = {"general": {"version": "0.0.1"}, "devices": {"inverters": {"inv": self.OLD_INVERTER}}}
        uncreated_config.write_text(json.dumps(data))
        self._check(coreabc.get_config(init=True))


class TestDocumentationMode:
    """Documentation mode is enabled explicitly, never by an imported Sphinx."""

    def test_imported_sphinx_does_not_enable_it(self, monkeypatch):
        import sphinx  # noqa: F401  # the module is in sys.modules now

        monkeypatch.delattr("sys._called_from_sphinx", raising=False)
        monkeypatch.setattr(ConfigEOS, "_force_documentation_mode", False)
        assert not ConfigEOS.documentation_mode()

    def test_sphinx_configuration_enables_it(self, monkeypatch):
        monkeypatch.setattr("sys._called_from_sphinx", True, raising=False)
        monkeypatch.setattr(ConfigEOS, "_force_documentation_mode", False)
        assert ConfigEOS.documentation_mode()

    def test_documentation_generators_enable_it(self, monkeypatch):
        monkeypatch.delattr("sys._called_from_sphinx", raising=False)
        monkeypatch.setattr(ConfigEOS, "_force_documentation_mode", True)
        assert ConfigEOS.documentation_mode()

    def test_optimization_solution_keys_are_left_out(self, monkeypatch):
        """Keys of a solution of a previous run do not reach the documentation."""
        from akkudoktoreos.optimization import optimization
        from akkudoktoreos.optimization.optimization import OptimizationCommonSettings

        solution = Mock()
        solution.solution.to_dataframe.return_value.columns.tolist.return_value = ["b", "a"]
        ems = Mock()
        ems.optimization_solution.return_value = solution
        monkeypatch.setattr(optimization, "get_ems", lambda: ems)
        monkeypatch.delattr("sys._called_from_sphinx", raising=False)
        settings = OptimizationCommonSettings()

        monkeypatch.setattr(ConfigEOS, "_force_documentation_mode", False)
        assert settings.keys == ["a", "b"]
        monkeypatch.setattr(ConfigEOS, "_force_documentation_mode", True)
        assert settings.keys == []


class TestConfigSetup:
    """The configuration can be created when its computed fields need it.

    A battery's computed fields resolve the battery profile, and the profile
    store reads its directories from the configuration. Rendering the
    configuration while ``ConfigEOS()`` is still being created must not fail.
    """

    @pytest.fixture
    def uncreated_config_with_battery(self, uncreated_config: Path) -> None:
        """Write a config file with a battery; get_config(init=True) creates the configuration."""
        uncreated_config.write_text(
            json.dumps(
                {
                    "devices": {
                        "batteries": {
                            "battery1": {
                                "device_id": "battery1",
                                "profile_adjustment": {"nominal_capacity_wh": 10240},
                            }
                        }
                    }
                }
            )
        )

    def test_config_with_battery_is_created(self, uncreated_config_with_battery):
        from akkudoktoreos.core.coreabc import get_config

        config = get_config(init=True)

        assert config.devices.batteries is not None
        assert config.devices.batteries["battery1"].effective_nominal_capacity_wh == 10240

    def test_config_with_battery_is_created_with_trace_logging(
        self, uncreated_config_with_battery
    ):
        """With trace logging the configuration is rendered during its creation."""
        from loguru import logger

        from akkudoktoreos.core.coreabc import get_config

        messages: list[str] = []
        sink_id = logger.add(
            lambda message: messages.append(message.record["message"]), level="TRACE"
        )
        try:
            config = get_config(init=True)
        finally:
            logger.remove(sink_id)

        assert config.devices.batteries is not None
        assert "battery1" in config.devices.batteries
        setup_messages = [m for m in messages if m.startswith("Config setup:")]
        assert len(setup_messages) == 1
        assert '"effective_nominal_capacity_wh": 10240' in setup_messages[0]

    def test_access_before_settings_are_loaded_raises(self, uncreated_config, monkeypatch):
        """During creation the configuration is usable only once its settings are loaded."""
        from akkudoktoreos.core import coreabc

        monkeypatch.setattr(coreabc, "_config_eos_setup_running", True)

        with pytest.raises(RuntimeError, match="before its settings are loaded"):
            coreabc.get_config(init=True)

    def test_access_after_settings_are_loaded_returns_config_in_setup(
        self, uncreated_config, monkeypatch
    ):
        """During creation the configuration is returned once its settings are loaded."""
        from akkudoktoreos.core import coreabc

        config_in_setup = SimpleNamespace(_initialized=True)
        monkeypatch.setattr(coreabc, "_config_eos_setup_running", True)
        monkeypatch.setitem(ConfigEOS._instances, ConfigEOS, config_in_setup)

        assert coreabc.get_config(init=True) is config_in_setup
