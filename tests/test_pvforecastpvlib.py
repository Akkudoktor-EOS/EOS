
"""Tests for PVForecastPVLib prediction provider."""

import bz2
import contextlib
import json
import os
import pickle
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import numpy as np
import pandas as pd
import pytest
import pytest_asyncio
from pvlib.solarposition import get_solarposition

from akkudoktoreos.core.cache import CacheFileStore
from akkudoktoreos.core.coreabc import get_ems, get_prediction
from akkudoktoreos.optimization.request.grid import (
    build_time_grid,
    read_series,
    slice_forecasts,
)
from akkudoktoreos.prediction.prediction import Prediction
from akkudoktoreos.prediction.pvforecastpvlib import (
    _CEC_SOURCE_PATH,
    PVForecastPVLib,
    PVForecastPVLibCommonSettings,
    _cec_cache,
    _cec_checked,
    _cec_database_current,
    _cec_fingerprint_path,
    _cec_inverters,
    _cec_inverters_path,
    _cec_modules,
    _cec_modules_path,
    _cec_sources_fingerprint,
    _load_cec_database,
    _update_cec_database,
)
from akkudoktoreos.prediction.weatherbrightsky import WheaterDataBrightSkyMapping
from akkudoktoreos.utils.datetimeutil import to_datetime, to_duration

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

# conftest for cec_databases fixture

@pytest.fixture
def provider(monkeypatch, config_eos):
    """Create a fresh PVForecastPVLib provider."""

    monkeypatch.setenv(
        "EOS_PVFORECAST__PVFORECAST_PROVIDER",
        "PVForecastPVLib",
    )

    PVForecastPVLib.reset_instance()
    return PVForecastPVLib()

@pytest.fixture
def cache_store():
    """Provide a fresh cache store."""
    return CacheFileStore()


@pytest.fixture(autouse=True)
def clear_database_cache():
    """Clear global CEC cache before every test."""
    _cec_cache.clear()
    _cec_checked.clear()
    yield
    _cec_cache.clear()
    _cec_checked.clear()


@pytest.fixture
def sample_settings_4planes(config_eos):
    """Fixture that adds settings data to the global config."""
    settings = {
        "general": {
            "latitude": 52.52,
            "longitude": 13.405,
        },
        "prediction": {
            "hours": 48,
            "historic_hours": 24,
        },
        "pvforecast": {
            "provider": "PVForecastPVLib",
            "max_planes": 4,
            "planes": [
                {
                    "surface_tilt": 7,
                    "surface_azimuth": 170,
                    "userhorizon": [20, 27, 22, 20],
                    "peakpower": 5.0,
                    "module_model": "AXITEC_AC_410MH_144S",
                    "inverter_model": "Sungrow__SH25T",
                    "inverter_paco": 10000,
                    "modules_per_string": 12,
                    "strings_per_inverter": 1,
                },
                {
                    "surface_tilt": 7,
                    "surface_azimuth": 90,
                    "userhorizon": [30, 30, 30, 50],
                    "peakpower": 4.8,
                    "module_model": "AXITEC_AC_410MH_144S",
                    "inverter_model": "Sungrow__SH25T",
                    "inverter_paco": 10000,
                    "modules_per_string": 12,
                    "strings_per_inverter": 1,
                },
                {
                    "surface_tilt": 60,
                    "surface_azimuth": 140,
                    "userhorizon": [60, 30, 0, 30],
                    "peakpower": 1.4,
                    "module_model": "AXITEC_AC_410MH_144S",
                    "inverter_model": "Sungrow__SH25T",
                    "inverter_paco": 2000,
                    "modules_per_string": 5,
                    "strings_per_inverter": 1,
                },
                {
                    "surface_tilt": 45,
                    "surface_azimuth": 185,
                    "userhorizon": [45, 25, 30, 60],
                    "peakpower": 1.6,
                    "module_model": "AXITEC_AC_410MH_144S",
                    "inverter_model": "Sungrow__SH25T",
                    "inverter_paco": 1400,
                    "modules_per_string": 4,
                    "strings_per_inverter": 1,
                },
            ],
        },
    }

    # Merge settings to config
    config_eos.merge_settings_from_dict(settings)
    assert config_eos.pvforecast.provider == "PVForecastPVLib"
    return config_eos


@pytest.fixture
def sample_settings_1plane(config_eos):
    """Fixture that adds settings data to the global config."""
    settings = {
        "general": {
            "latitude": 52.52,
            "longitude": 13.405,
        },
        "prediction": {
            "hours": 48,
            "historic_hours": 24,
        },
        "pvforecast": {
            "provider": "PVForecastPVLib",
            "planes": [
                {
                    "surface_tilt": 7,
                    "surface_azimuth": 170,
                    "userhorizon": [20, 27, 22, 20],
                    "peakpower": 5.0,
                    "module_model": "AXITEC_AC_410MH_144S",
                    "inverter_model": "Sungrow__SH25T",
                    "inverter_paco": 10000,
                    "modules_per_string": 12,
                    "strings_per_inverter": 1,
                },
            ],
        },
    }

    # Merge settings to config
    config_eos.merge_settings_from_dict(settings)
    assert config_eos.pvforecast.provider == "PVForecastPVLib"
    return config_eos


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

class TestLoadUpdateCECDatabase:
    """Test for CEC databases."""

    def test_load_cec_inverters_database(self, config_eos):
        """Test generated inverter database looks sane."""

        inverters = _cec_inverters()

        assert "Sungrow__SH25T" in inverters

        inverter = inverters["Sungrow__SH25T"]

        required = [
            "Paco",
            "Pdco",
            "Vdco",
            "Pso",
            "Mppt_low",
            "Mppt_high",
        ]

        for key in required:
            assert key in inverter.index
            assert pd.notna(inverter[key]), f"{key} is NaN"

        assert inverter["Paco"] > 0
        assert inverter["Pdco"] > 0
        assert inverter["Vdco"] > 0
        assert inverter["Mppt_low"] < inverter["Mppt_high"]


    def test_load_cec_modules_database(self, config_eos):
        """Test generated module database looks sane."""

        modules = _cec_modules()

        assert "AXITEC_AC_410MH_144S" in modules

        module = modules["AXITEC_AC_410MH_144S"]

        #
        # Required CEC parameters
        #
        required = [
            "STC",
            "PTC",
            "I_sc_ref",
            "V_oc_ref",
            "I_mp_ref",
            "V_mp_ref",
            "a_ref",
            "I_L_ref",
            "I_o_ref",
            "R_s",
            "R_sh_ref",
            "Adjust",
            "alpha_sc",
            "beta_oc",
            "gamma_pmp",
            "N_s",
        ]
        for key in required:
            assert key in module.index
            assert pd.notna(module[key]), f"{key} is NaN"

        #
        # Numeric CEC parameters
        #
        numeric = [
            "STC",
            "I_sc_ref",
            "V_oc_ref",
            "I_mp_ref",
            "V_mp_ref",
            "a_ref",
            "I_L_ref",
            "I_o_ref",
            "R_s",
            "R_sh_ref",
        ]
        for key in numeric:
            assert isinstance(module[key], (int, float))

        #
        # Physical sanity checks
        #
        assert module["STC"] > 0
        assert module["PTC"] > 0

        assert module["V_mp_ref"] > 0
        assert module["I_mp_ref"] > 0
        assert module["V_oc_ref"] > module["V_mp_ref"]
        assert module["I_sc_ref"] > module["I_mp_ref"]

        assert module["a_ref"] > 0
        assert module["I_L_ref"] > 0
        assert module["I_o_ref"] > 0
        assert module["R_s"] >= 0
        assert module["R_sh_ref"] > 0

        #
        # STC consistency (within ~5%)
        #
        assert abs(
            module["V_mp_ref"] * module["I_mp_ref"] - module["STC"]
        ) < 0.05 * module["STC"]


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


class TestPVForecastPVLibCommonSettings:
    """Tests for PVForecastPVLibCommonSettings."""

    def test_create_settings(self):
        """Settings object can be created."""
        settings = PVForecastPVLibCommonSettings()

        assert settings is not None


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


class TestCECDatabase:
    """Tests for CEC database handling."""

    def test_modules_database_path(self, config_eos):
        """Module database path ends with expected filename."""

        path = _cec_modules_path()

        assert path.name == "cec_modules.pbz2"

    def test_inverters_database_path(self, config_eos):
        """Inverter database path ends with expected filename."""

        path = _cec_inverters_path()

        assert path.name == "cec_inverters.pbz2"

    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.pickle.load",
    )
    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.bz2.BZ2File",
    )
    def test_load_database(
        self,
        mock_bz2,
        mock_pickle,
        tmp_path,
    ):
        """Database is loaded from pickle."""

        database = pd.DataFrame({"A": [1]})

        mock_pickle.return_value = database

        path = tmp_path / "db.pbz2"

        path.touch()

        loaded = _load_cec_database(path)

        assert loaded is database

        mock_pickle.assert_called_once()

    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.pickle.load",
    )
    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.bz2.BZ2File",
    )
    def test_load_database_uses_cache(
        self,
        mock_bz2,
        mock_pickle,
        tmp_path,
    ):
        """Loading same database twice uses memory cache."""

        database = pd.DataFrame({"A": [1]})

        mock_pickle.return_value = database

        path = tmp_path / "db.pbz2"

        path.touch()

        db1 = _load_cec_database(path)
        db2 = _load_cec_database(path)

        assert db1 is db2

        mock_pickle.assert_called_once()

    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib._update_cec_database",
    )
    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.pickle.load",
    )
    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.bz2.BZ2File",
    )
    def test_missing_database_creates_database(
        self,
        mock_bz2,
        mock_pickle,
        mock_update,
        tmp_path,
    ):
        """Missing database triggers recreation."""

        database = pd.DataFrame({"A": [1]})

        mock_pickle.return_value = database

        path = tmp_path / "missing.pbz2"

        #
        # Simulate creation by update routine.
        #
        def create_database():
            path.touch()

        mock_update.side_effect = create_database

        loaded = _load_cec_database(path)

        assert loaded is database

        mock_update.assert_called_once()

    def test_damaged_database_is_built_again(self, tmp_path, monkeypatch):
        """E.g. half a file, left by an interrupted write."""
        path = tmp_path / "damaged.pbz2"
        content = bz2.compress(pickle.dumps(pd.DataFrame({"A": range(1000)})))
        path.write_bytes(content[: len(content) // 2])
        _cec_fingerprint_path(path).write_text(_cec_sources_fingerprint())
        monkeypatch.setattr(
            "akkudoktoreos.prediction.pvforecastpvlib._update_cec_database",
            lambda: path.write_bytes(content),
        )

        assert len(_load_cec_database(path)) == 1000

    def test_two_threads_share_one_build(self, tmp_path, monkeypatch):
        module = "akkudoktoreos.prediction.pvforecastpvlib."
        monkeypatch.setattr(module + "_load_cec_database", _load_cec_database)
        monkeypatch.setattr(module + "_update_cec_database", _update_cec_database)
        monkeypatch.setattr(module + "_cec_modules_path", lambda: tmp_path / "modules.pbz2")
        monkeypatch.setattr(module + "_cec_inverters_path", lambda: tmp_path / "inverters.pbz2")
        both_write = threading.Barrier(2)
        replace = os.replace

        def replace_together(source, target):
            with contextlib.suppress(threading.BrokenBarrierError):
                both_write.wait(timeout=0.2)  # the threads meet here only without the lock
            replace(source, target)

        def retrieve_sam(*args, **kwargs):
            return pd.DataFrame({"A": [1]})

        monkeypatch.setattr("pvlib.pvsystem.retrieve_sam", retrieve_sam)
        monkeypatch.setattr(module + "os.replace", replace_together)
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(_cec_modules), pool.submit(_cec_inverters)]
        assert [len(result.result()) for result in results] == [1, 1]

    def test_an_interrupted_write_leaves_no_database(self, tmp_path, monkeypatch):
        module = "akkudoktoreos.prediction.pvforecastpvlib."
        folder = tmp_path / "cec"
        folder.mkdir()
        monkeypatch.setattr(module + "_cec_modules_path", lambda: folder / "modules.pbz2")
        monkeypatch.setattr(module + "_cec_inverters_path", lambda: folder / "inverters.pbz2")
        monkeypatch.setattr(
            "pvlib.pvsystem.retrieve_sam", lambda *args, **kwargs: pd.DataFrame({"A": [1]})
        )

        def interrupted(database, file):
            file.write(b"half")
            raise OSError("No space left on device")

        monkeypatch.setattr(module + "pickle.dump", interrupted)
        with pytest.raises(OSError, match="No space left"):
            _update_cec_database()
        assert list(folder.iterdir()) == []

    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.pickle.load",
    )
    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.bz2.BZ2File",
    )
    def test_cache_contains_loaded_database(
        self,
        mock_bz2,
        mock_pickle,
        tmp_path,
    ):
        """Database is inserted into cache after loading."""

        database = pd.DataFrame({"A": [1]})

        mock_pickle.return_value = database

        path = tmp_path / "db.pbz2"

        path.touch()

        _load_cec_database(path)

        assert path in _cec_cache

        _, cached = _cec_cache[path]

        assert cached is database

    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.pickle.load",
    )
    @patch(
        "akkudoktoreos.prediction.pvforecastpvlib.bz2.BZ2File",
    )
    def test_reload_when_timestamp_changes(
        self,
        mock_bz2,
        mock_pickle,
        tmp_path,
    ):
        """Changing mtime forces reload."""

        db1 = pd.DataFrame({"A": [1]})
        db2 = pd.DataFrame({"A": [2]})

        mock_pickle.side_effect = [
            db1,
            db2,
        ]

        path = tmp_path / "db.pbz2"

        path.touch()

        first = _load_cec_database(path)

        #
        # Force new modification time.
        #
        previous = path.stat()
        os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000_000))

        second = _load_cec_database(path)

        assert first is db1
        assert second is db2

        assert mock_pickle.call_count == 2


# ---------------------------------------------------------------------------
# Helper methods
# ---------------------------------------------------------------------------


class TestHelpers:
    """Tests for helper methods."""

    @pytest.mark.parametrize(
        ("device_type", "params", "expected"),
        [
            (
                "module",
                {"STC": 410.0},
                410.0,
            ),
            (
                "module",
                {
                    "I_mp_ref": 10.0,
                    "V_mp_ref": 40.0,
                },
                400.0,
            ),
            (
                "inverter",
                {"Paco": 5000.0},
                5000.0,
            ),
            (
                "inverter",
                {"Pdco": 5100.0},
                5100.0,
            ),
            (
                "module",
                {},
                None,
            ),
            (
                "inverter",
                {},
                None,
            ),
            (
                "unknown",
                {},
                None,
            ),
        ],
    )
    def test_get_model_power(
        self,
        provider,
        device_type,
        params,
        expected,
    ):
        """Test extraction of power from model parameters."""

        assert (
            provider._get_model_power(
                params,
                device_type,
            )
            == expected
        )

    @patch("akkudoktoreos.prediction.pvforecastpvlib.logger.warning")
    def test_warn_once(self, mock_warning, provider):
        """A warning shall only be logged once."""
        provider._warned_features.clear()

        provider._warn_once("feature1", "test warning")
        provider._warn_once("feature1", "test warning")

        mock_warning.assert_called_once_with("test warning")

    @patch("akkudoktoreos.prediction.pvforecastpvlib.logger.warning")
    def test_warn_twice_for_different_features(self, mock_warning, provider):
        """Different features shall each generate one warning."""
        provider._warned_features.clear()

        provider._warn_once("feature1", "test warning1")
        provider._warn_once("feature2", "test warning2")

        assert mock_warning.call_count == 2

    def test_find_closest_module(self, provider):
        """Closest module shall be selected."""

        database = pd.DataFrame(
            {
                "ModuleA": {
                    "STC": 400.0,
                },
                "ModuleB": {
                    "STC": 425.0,
                },
                "ModuleC": {
                    "STC": 600.0,
                },
            }
        )

        model = provider._find_closest_model(
            430.0,
            database,
            "module",
        )

        assert model is not None
        assert model.name == "ModuleB"

    def test_find_closest_inverter(self, provider):
        """Closest inverter shall be selected."""

        database = pd.DataFrame(
            {
                "InvA": {
                    "Paco": 3000,
                },
                "InvB": {
                    "Paco": 5000,
                },
                "InvC": {
                    "Paco": 8000,
                },
            }
        )

        model = provider._find_closest_model(
            5200,
            database,
            "inverter",
        )

        assert model is not None
        assert model.name == "InvB"

    def test_find_closest_returns_none(self, provider):
        """No suitable model returns None."""

        database = pd.DataFrame(
            {
                "ModuleA": {
                    "Foo": 1,
                },
                "ModuleB": {
                    "Bar": 2,
                },
            }
        )

        model = provider._find_closest_model(
            400,
            database,
            "module",
        )

        assert model is None

    def test_get_model_by_name(self, provider):
        """Retrieve model by exact name."""

        database = {
            "ModuleA": {
                "STC": 400,
            },
            "ModuleB": {
                "STC": 500,
            },
        }

        model = provider._get_model(
            "ModuleB",
            database,
            "module",
        )

        assert model["STC"] == 500

    def test_get_model_by_numeric_string(self, provider):
        """Numeric strings shall search nearest model."""

        database = pd.DataFrame(
            {
                "ModuleA": {
                    "STC": 400,
                },
                "ModuleB": {
                    "STC": 450,
                },
            }
        )

        model = provider._get_model(
            "430",
            database,
            "module",
        )

        assert model.name == "ModuleB"

    def test_get_model_by_integer(self, provider):
        """Integer power shall search nearest model."""

        database = pd.DataFrame(
            {
                "ModuleA": {
                    "STC": 300,
                },
                "ModuleB": {
                    "STC": 420,
                },
            }
        )

        model = provider._get_model(
            410,
            database,
            "module",
        )

        assert model.name == "ModuleB"

    def test_get_model_by_float(self, provider):
        """Float power shall search nearest model."""

        database = pd.DataFrame(
            {
                "ModuleA": {
                    "STC": 410.0,
                },
                "ModuleB": {
                    "STC": 600.0,
                },
            }
        )

        model = provider._get_model(
            405.0,
            database,
            "module",
        )

        assert model.name == "ModuleA"

    def test_get_model_invalid_name(self, provider):
        """Unknown model names shall raise KeyError."""

        database = {
            "ModuleA": {
                "STC": 300,
            },
        }

        with pytest.raises(KeyError):
            provider._get_model(
                "UnknownModule",
                database,
                "module",
            )

    def test_get_model_invalid_type(self, provider):
        """Unsupported model specification returns None."""

        database: dict = {}

        model = provider._get_model(
            ["invalid"],
            database,
            "module",
        )

        assert model is None

    def test_get_model_empty_database(self, provider):
        """Empty database returns None."""

        database = pd.DataFrame()

        model = provider._find_closest_model(
            400,
            database,
            "module",
        )

        assert model is None

# ---------------------------------------------------------------------------
# Static helper methods
# ---------------------------------------------------------------------------


class TestStaticMethods:
    """Tests for static helper methods."""

    def test_add_cyclic_hour_features(self):
        """Hour sine/cosine features shall be added."""

        index = pd.date_range(
            "2024-06-01",
            periods=24,
            freq="h",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(index=index)

        result = PVForecastPVLib.add_cyclic_hour_features(weather)

        assert "hour_sin" in result.columns
        assert "hour_cos" in result.columns

        assert len(result) == 24

    def test_add_cyclic_hour_features_preserves_dataframe(self):
        """Original weather columns shall be preserved."""

        index = pd.date_range(
            "2024-06-01",
            periods=4,
            freq="h",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(
            {
                "ghi": [100, 200, 300, 400],
                "temp_air": [10, 11, 12, 13],
            },
            index=index,
        )

        result = PVForecastPVLib.add_cyclic_hour_features(weather)

        assert "ghi" in result.columns
        assert "temp_air" in result.columns
        assert "hour_sin" in result.columns
        assert "hour_cos" in result.columns

    def test_add_cyclic_hour_features_midnight(self):
        """Midnight encoding shall be (0,+1)."""

        index = pd.DatetimeIndex(
            [
                "2024-06-01 00:00",
            ],
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(index=index)

        result = PVForecastPVLib.add_cyclic_hour_features(weather)

        assert abs(result.iloc[0]["hour_sin"]) < 1e-10
        assert result.iloc[0]["hour_cos"] == pytest.approx(1.0)

    def test_add_cyclic_hour_features_noon(self):
        """Noon encoding shall be (0,-1)."""

        index = pd.DatetimeIndex(
            [
                "2024-06-01 12:00",
            ],
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(index=index)

        result = PVForecastPVLib.add_cyclic_hour_features(weather)

        assert abs(result.iloc[0]["hour_sin"]) < 1e-10
        assert result.iloc[0]["hour_cos"] == pytest.approx(-1.0)

    def test_add_cyclic_hour_features_requires_datetimeindex(self):
        """DatetimeIndex is required."""

        weather = pd.DataFrame(index=[0, 1, 2])

        with pytest.raises(
            ValueError,
            match="DatetimeIndex",
        ):
            PVForecastPVLib.add_cyclic_hour_features(weather)

    def test_compute_solar_angles(self):
        """Solar angles shall be added."""

        index = pd.date_range(
            "2024-06-01",
            periods=8,
            freq="h",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(index=index)

        result = PVForecastPVLib.compute_solar_angles(
            weather,
            latitude=48.0,
            longitude=10.0,
        )

        assert "solar_azimuth" in result.columns
        assert "solar_elevation" in result.columns

        assert len(result) == len(weather)

    def test_compute_solar_angles_preserves_columns(self):
        """Existing weather columns shall remain."""

        index = pd.date_range(
            "2024-06-01",
            periods=3,
            freq="h",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(
            {
                "ghi": [0, 200, 800],
                "dni": [0, 150, 700],
            },
            index=index,
        )

        result = PVForecastPVLib.compute_solar_angles(
            weather,
            latitude=48.0,
            longitude=10.0,
        )

        assert "ghi" in result.columns
        assert "dni" in result.columns
        assert "solar_azimuth" in result.columns
        assert "solar_elevation" in result.columns

    def test_compute_solar_angles_elevation_range(self):
        """Solar elevation shall stay within physical limits."""

        index = pd.date_range(
            "2024-06-01",
            periods=24,
            freq="h",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(index=index)

        result = PVForecastPVLib.compute_solar_angles(
            weather,
            latitude=48.0,
            longitude=10.0,
        )

        assert (result["solar_elevation"] <= 90).all()
        assert (result["solar_elevation"] >= -90).all()

    def test_compute_solar_angles_azimuth_range(self):
        """Solar azimuth shall stay within physical limits."""

        index = pd.date_range(
            "2024-06-01",
            periods=24,
            freq="h",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(index=index)

        result = PVForecastPVLib.compute_solar_angles(
            weather,
            latitude=48.0,
            longitude=10.0,
        )

        assert (result["solar_azimuth"] >= 0).all()
        assert (result["solar_azimuth"] <= 360).all()


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------


class TestProvider:
    """Tests for PVForecastPVLib provider."""

    def test_provider_id(self, provider):
        """Provider shall return correct identifier."""

        assert provider.provider_id() == "PVForecastPVLib"

    def test_singleton_instance(self, provider):
        """Provider behaves as singleton."""

        another = PVForecastPVLib()

        assert provider is another

    def test_enabled(self, config_eos, provider):
        """Provider shall be enabled by default."""
        config_eos.pvforecast.provider = "PVForecastPVLib"

        assert provider.enabled()

    def test_disabled_when_wrong_provider(
        self,
        monkeypatch,
        provider,
    ):
        """Wrong provider name disables provider."""

        monkeypatch.setenv(
            "EOS_PVFORECAST__PVFORECAST_PROVIDER",
            "InvalidProvider",
        )

        provider.config.reset_settings()

        assert not provider.enabled()

    @pytest.mark.asyncio
    async def test_update_without_planes(
        self,
        provider,
        config_eos,
    ):
        """No PV planes shall raise."""

        config_eos.pvforecast.planes = []

        with pytest.raises(
            ValueError,
            match="plane",
        ):
            await provider.update_data(
                force_enable=True,
                force_update=True,
            )

    @pytest.mark.asyncio
    async def test_update_requests_weather_dataframe(
        self,
        provider,
        sample_settings_4planes,
    ):
        """Weather dataframe shall be requested with correct parameters."""

        weather = pd.DataFrame()


        with patch.object(
            Prediction,
            "keys_to_dataframe",
            return_value=weather,
        ) as mock_weather:

            with patch.object(
                provider,
                "_calculate_pvlib_power",
                return_value=pd.DataFrame(columns=["dc", "ac"]),
            ):

                await provider.update_data(
                    force_enable=True,
                    force_update=True,
                )

        mock_weather.assert_called_once()

        kwargs = mock_weather.call_args.kwargs

        assert kwargs["interval"] == to_duration("15 minutes")
        assert kwargs["fill_method"] == "linear"
        assert kwargs["resample_method"] == "mean"
        assert kwargs["dropna"] is True
        assert kwargs["boundary"] == "context"
        assert kwargs["align_to_interval"] is True

    @pytest.mark.asyncio
    async def test_update_requests_expected_weather_keys(
        self,
        provider,
        sample_settings_4planes,
    ):
        """Expected weather keys shall be requested."""

        with patch.object(
            Prediction,
            "keys_to_dataframe",
            return_value=pd.DataFrame(),
        ) as mock_weather:

            with patch.object(
                provider,
                "_calculate_pvlib_power",
                return_value=pd.DataFrame(columns=["dc", "ac"]),
            ):

                await provider.update_data(
                    force_enable=True,
                    force_update=True,
                )

        keys = mock_weather.call_args.kwargs["keys"]

        assert keys == [
            "weather_temp_air",
            "weather_relative_humidity",
            "weather_preciptable_water",
            "weather_total_clouds",
            "weather_wind_speed",
            "weather_ghi",
            "weather_dhi",
            "weather_dni",
        ]

    @pytest.mark.asyncio
    async def test_weather_columns_are_renamed(
        self,
        provider,
        sample_settings_4planes,
    ):
        """Weather dataframe shall be renamed before calculation."""

        weather = pd.DataFrame(
            {
                "weather_temp_air": [20],
                "weather_relative_humidity": [60],
                "weather_preciptable_water": [2],
                "weather_total_clouds": [50],
                "weather_wind_speed": [4],
                "weather_ghi": [500],
                "weather_dhi": [100],
                "weather_dni": [600],
            }
        )

        with patch.object(
            Prediction,
            "keys_to_dataframe",
            return_value=weather,
        ), patch.object(
            PVForecastPVLib,
            "_weather_end",
            return_value=provider.ems_start_datetime.add(days=10),
        ):

            with patch.object(
                provider,
                "_calculate_pvlib_power",
                return_value=pd.DataFrame(columns=["dc", "ac"]),
            ) as mock_calc:

                await provider.update_data(
                    force_enable=True,
                    force_update=True,
                )

        dataframe = mock_calc.call_args.args[0]

        assert "temp_air" in dataframe.columns
        assert "relative_humidity" in dataframe.columns
        assert "precipitable_water" in dataframe.columns
        assert "cloud_cover" in dataframe.columns
        # km/h in the weather records, m/s in PVLib
        assert dataframe["wind_speed"].tolist() == pytest.approx([4 / 3.6])
        assert "ghi" in dataframe.columns
        assert "dhi" in dataframe.columns
        assert "dni" in dataframe.columns

    @pytest.mark.asyncio
    async def test_calculate_called_once(
        self,
        provider,
        sample_settings_1plane,
    ):
        """PVLib calculation shall be executed once."""

        with patch.object(
            Prediction,
            "keys_to_dataframe",
            return_value=pd.DataFrame(),
        ):

            with patch.object(
                provider,
                "_calculate_pvlib_power",
                return_value=pd.DataFrame(columns=["dc", "ac"]),
            ) as mock_calc:

                await provider.update_data(
                    force_enable=True,
                    force_update=True,
                )

        mock_calc.assert_called_once()

    @pytest.mark.asyncio
    async def test_update_values_written(
        self,
        provider,
        sample_settings_4planes,
    ):
        """Calculated values shall be stored."""

        weather = pd.DataFrame()

        forecast = pd.DataFrame(
            {
                "pv_dc_power": [1000.0, 1100.0],
                "ac_power": [950.0, 1050.0],
            },
            index=pd.date_range(
                "2024-01-01",
                periods=2,
                freq="15min",
                tz="Europe/Berlin",
            ),
        )

        with patch.object(
            Prediction,
            "keys_to_dataframe",
            return_value=weather,
        ):

            with patch.object(
                provider,
                "_calculate_pvlib_power",
                return_value=forecast,
            ):

                with patch.object(
                    provider,
                    "_update_value",
                ) as mock_update:

                    await provider.update_data(
                        force_enable=True,
                        force_update=True,
                    )

        assert mock_update.call_count == 4

    @pytest.mark.asyncio
    async def test_empty_forecast(
        self,
        provider,
        sample_settings_4planes,
    ):
        """Empty forecast shall not write values."""

        with patch.object(
            Prediction,
            "keys_to_dataframe",
            return_value=pd.DataFrame(),
        ):

            with patch.object(
                provider,
                "_calculate_pvlib_power",
                return_value=pd.DataFrame(columns=["dc", "ac"]),
            ):

                with patch.object(
                    provider,
                    "_update_value",
                ) as mock_update:

                    await provider.update_data(
                        force_enable=True,
                        force_update=True,
                    )

        mock_update.assert_not_called()


# ---------------------------------------------------------------------------
# PVLib calculation
# ---------------------------------------------------------------------------


class TestCalculation:
    """Tests for PVLib power calculation."""


    @patch("pvlib.modelchain.ModelChain")
    @patch("pvlib.location.Location")
    def test_location_created(
        self,
        mock_location,
        mock_modelchain,
        provider,
        sample_settings_1plane,
    ):
        """Location shall be created with configured coordinates."""

        weather = pd.DataFrame(
            {
                "ghi": [0.0],
                "dni": [0.0],
                "dhi": [0.0],
                "temp_air": [20.0],
                "wind_speed": [2.0],
                "relative_humidity": [60.0],
                "precipitable_water": [1.5],
                "cloud_cover": [50.0],
            },
            index=pd.date_range(
                "2024-06-01",
                periods=1,
                freq="15min",
                tz="Europe/Berlin",
            ),
        )

        mc = MagicMock()
        mc.results.ac = pd.Series([0.0], index=weather.index)
        mc.results.dc = pd.DataFrame(
            {
                "p_mp": [0.0],
            },
            index=weather.index,
        )
        mock_modelchain.return_value = mc

        provider._calculate_pvlib_power(weather)

        mock_location.assert_called_once()

    @patch("pvlib.modelchain.ModelChain")
    def test_modelchain_run_called(
        self,
        mock_modelchain,
        provider,
        sample_settings_1plane,
    ):
        """ModelChain.run_model shall be executed."""

        weather = pd.DataFrame(
            {
                "ghi": [0.0],
                "dni": [0.0],
                "dhi": [0.0],
                "temp_air": [20.0],
                "wind_speed": [2.0],
                "relative_humidity": [60.0],
                "precipitable_water": [1.5],
                "cloud_cover": [50.0],
            },
            index=pd.date_range(
                "2024-06-01",
                periods=1,
                freq="15min",
                tz="Europe/Berlin",
            ),
        )

        mc = MagicMock()
        mc.results.ac = pd.Series([0.0], index=weather.index)
        mc.results.dc = pd.DataFrame(
            {
                "p_mp": [0.0],
            },
            index=weather.index,
        )

        mock_modelchain.return_value = mc

        provider._calculate_pvlib_power(weather)

        mc.run_model.assert_called_once()
        pd.testing.assert_frame_equal(mc.run_model.call_args.args[0], weather)

    @patch("pvlib.modelchain.ModelChain")
    def test_negative_power_clipped(
        self,
        mock_modelchain,
        provider,
        sample_settings_4planes,
    ):
        """Negative power shall be clipped to zero."""

        weather = pd.DataFrame(
            {
                "ghi": [0.0],
                "dni": [0.0],
                "dhi": [0.0],
                "temp_air": [20.0],
                "wind_speed": [2.0],
                "relative_humidity": [60.0],
                "precipitable_water": [1.5],
                "cloud_cover": [50.0],
            },
            index=pd.date_range(
                "2024-06-01",
                periods=2,
                freq="15min",
                tz="Europe/Berlin",
            ),
        )

        mc = MagicMock()

        mc.results.dc = pd.DataFrame(
            {
                "p_mp": [-100.0, 500.0],
            },
            index=weather.index,
        )

        mc.results.ac = pd.Series(
            [-50.0, 450.0],
            index=weather.index,
        )

        mock_modelchain.return_value = mc

        result = provider._calculate_pvlib_power(weather)

        assert (result["pv_dc_power"] >= 0).all()
        assert (result["ac_power"] >= 0).all()

    @patch("pvlib.modelchain.ModelChain")
    def test_dataframe_columns(
        self,
        mock_modelchain,
        provider,
        sample_settings_4planes,
    ):
        """Returned dataframe contains expected columns."""

        weather = pd.DataFrame(
            {
                "ghi": [0.0],
                "dni": [0.0],
                "dhi": [0.0],
                "temp_air": [20.0],
                "wind_speed": [2.0],
                "relative_humidity": [60.0],
                "precipitable_water": [1.5],
                "cloud_cover": [50.0],
            },
            index=pd.date_range(
                "2024-06-01",
                periods=1,
                freq="15min",
                tz="Europe/Berlin",
            ),
        )

        mc = MagicMock()

        mc.results.dc = pd.DataFrame(
            {
                "p_mp": [1000.0],
            },
            index=weather.index,
        )
        mc.results.ac = pd.Series([950.0], index=weather.index)

        mock_modelchain.return_value = mc

        result = provider._calculate_pvlib_power(weather)

        assert "pv_dc_power" in result.columns
        assert "ac_power" in result.columns

    @patch("pvlib.modelchain.ModelChain")
    def test_result_index_preserved(
        self,
        mock_modelchain,
        provider,
        sample_settings_4planes,
    ):
        """Returned dataframe preserves weather index."""

        index = pd.date_range(
            "2024-06-01",
            periods=4,
            freq="15min",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(
            {
                "ghi": [0.0] * 4,
                "dni": [0.0] * 4,
                "dhi": [0.0] * 4,
                "temp_air": [20.0] * 4,
                "wind_speed": [2.0] * 4,
                "relative_humidity": [60.0] * 4,
                "precipitable_water": [1.5] * 4,
                "cloud_cover": [50.0] * 4,
            },
            index=index,
        )

        mc = MagicMock()

        mc.results.dc = pd.DataFrame(
            {
                "p_mp": [1.0] * 4,
            },
            index=index,
        )

        mc.results.ac = pd.Series(
            [1.0] * 4,
            index=index,
        )

        mock_modelchain.return_value = mc

        result = provider._calculate_pvlib_power(weather)

        pd.testing.assert_index_equal(
            result.index,
            weather.index,
        )

    @patch("pvlib.modelchain.ModelChain")
    def test_shared_inverter_cap_and_loss(
        self,
        mock_modelchain,
        provider,
        sample_settings_4planes,
    ):
        """Planes sharing one inverter shall not exceed its rating; loss shall apply.

        The 4-plane fixture configures inverter_paco 10000/10000/2000/1400
        with the default loss of 14 %. With 9000 W AC per plane, the two
        planes sharing the 10000 W inverter must contribute 10000 W together
        instead of 15480 W, and every plane's output must carry the loss.
        """

        index = pd.date_range(
            "2024-06-01",
            periods=2,
            freq="15min",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(
            {
                "ghi": [900.0] * 2,
                "dni": [800.0] * 2,
                "dhi": [100.0] * 2,
                "temp_air": [20.0] * 2,
                "wind_speed": [2.0] * 2,
                "relative_humidity": [60.0] * 2,
                "precipitable_water": [1.5] * 2,
                "cloud_cover": [0.0] * 2,
            },
            index=index,
        )

        mc = MagicMock()

        mc.results.dc = pd.DataFrame(
            {
                "p_mp": [10000.0, 10000.0],
            },
            index=index,
        )

        mc.results.ac = pd.Series(
            [9000.0, 9000.0],
            index=index,
        )

        mock_modelchain.return_value = mc

        result = provider._calculate_pvlib_power(weather)

        # Loss factor 0.86: DC 4 x 10000 x 0.86 = 34400.
        assert result["pv_dc_power"].tolist() == pytest.approx([34400.0, 34400.0])
        # AC per plane 9000 x 0.86 = 7740; shared 10000 W cap clips
        # 7740 + 7740 to 10000; single-plane caps clip 7740 to 2000 and 1400.
        assert result["ac_power"].tolist() == pytest.approx([13400.0, 13400.0])

    @patch("pvlib.modelchain.ModelChain")
    def test_loss_applies_without_clipping(
        self,
        mock_modelchain,
        provider,
        sample_settings_1plane,
    ):
        """Configured loss shall reduce power even below the inverter rating."""

        index = pd.date_range(
            "2024-06-01",
            periods=1,
            freq="15min",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(
            {
                "ghi": [900.0],
                "dni": [800.0],
                "dhi": [100.0],
                "temp_air": [20.0],
                "wind_speed": [2.0],
                "relative_humidity": [60.0],
                "precipitable_water": [1.5],
                "cloud_cover": [0.0],
            },
            index=index,
        )

        mc = MagicMock()

        mc.results.dc = pd.DataFrame(
            {
                "p_mp": [10000.0],
            },
            index=index,
        )

        mc.results.ac = pd.Series(
            [9000.0],
            index=index,
        )

        mock_modelchain.return_value = mc

        result = provider._calculate_pvlib_power(weather)

        # Single plane, default loss 14 %: 10000 x 0.86 = 8600 DC,
        # 9000 x 0.86 = 7740 AC, below the 10000 W inverter rating.
        assert result["pv_dc_power"].tolist() == pytest.approx([8600.0])
        assert result["ac_power"].tolist() == pytest.approx([7740.0])

    def test_get_model_power_none(self, provider):
        """Unknown model parameters return None."""

        assert provider._get_model_power({}, "module") is None

    def test_find_closest_model_empty(self, provider):
        """Empty model database returns None."""

        model = provider._find_closest_model(
            400,
            pd.DataFrame(),
            "module",
        )

        assert model is None


# ---------------------------------------------------------------------------
# Integration tests
# ---------------------------------------------------------------------------


class TestIntegration:
    """Integration tests using the real PVLib implementation."""

    def test_single_plane_produces_power(
        self,
        provider,
        sample_settings_1plane,
    ):
        """A realistic weather profile shall produce PV power."""

        index = pd.date_range(
            "2024-06-21 08:00",
            periods=16,
            freq="15min",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(
            {
                "ghi": [0, 50, 150, 300, 500, 700, 850, 900,
                        900, 850, 700, 500, 300, 150, 50, 0],
                "dni": [0, 30, 120, 250, 450, 650, 800, 850,
                        850, 800, 650, 450, 250, 120, 30, 0],
                "dhi": [0, 20, 30, 50, 60, 70, 80, 90,
                        90, 80, 70, 60, 50, 30, 20, 0],
                "temp_air": [20.0] * 16,
                "wind_speed": [2.0] * 16,
                "relative_humidity": [55.0] * 16,
                "precipitable_water": [1.5] * 16,
                "cloud_cover": [10.0] * 16,
            },
            index=index,
        )

        result = provider._calculate_pvlib_power(weather)

        assert not result.empty
        assert (result["pv_dc_power"] >= 0).all()
        assert (result["ac_power"] >= 0).all()

        #
        # At least one timestep shall generate power.
        #
        assert result["pv_dc_power"].max() > 0
        assert result["ac_power"].max() > 0

    def test_four_planes_generate_more_energy(
        self,
        provider,
        sample_settings_4planes,
    ):
        """Four PV planes shall produce positive total power."""

        index = pd.date_range(
            "2024-06-21 11:00",
            periods=8,
            freq="15min",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(
            {
                "ghi": [900.0] * 8,
                "dni": [800.0] * 8,
                "dhi": [100.0] * 8,
                "temp_air": [25.0] * 8,
                "wind_speed": [2.0] * 8,
                "relative_humidity": [45.0] * 8,
                "precipitable_water": [1.5] * 8,
                "cloud_cover": [0.0] * 8,
            },
            index=index,
        )

        result = provider._calculate_pvlib_power(weather)

        assert result["pv_dc_power"].sum() > 0
        assert result["ac_power"].sum() > 0

    def test_zero_irradiance_gives_zero_power(
        self,
        provider,
        sample_settings_1plane,
    ):
        """No irradiance shall result in zero power."""

        index = pd.date_range(
            "2024-06-21",
            periods=8,
            freq="15min",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(
            {
                "ghi": [0.0] * 8,
                "dni": [0.0] * 8,
                "dhi": [0.0] * 8,
                "temp_air": [20.0] * 8,
                "wind_speed": [2.0] * 8,
                "relative_humidity": [60.0] * 8,
                "precipitable_water": [1.5] * 8,
                "cloud_cover": [100.0] * 8,
            },
            index=index,
        )

        result = provider._calculate_pvlib_power(weather)

        assert result["pv_dc_power"].max() == pytest.approx(0.0)
        assert result["ac_power"].max() == pytest.approx(0.0)

    @pytest.fixture
    def sunny_weather(self) -> pd.DataFrame:
        """Constant weather of a clear day in June, from 06:00 to 18:00."""
        return pd.DataFrame(
            {
                "ghi": 600.0,
                "dni": 700.0,
                "dhi": 100.0,
                "temp_air": 20.0,
                "wind_speed": 2.0,
                "relative_humidity": 50.0,
                "precipitable_water": 1.5,
                "cloud_cover": 0.0,
            },
            index=pd.date_range("2024-06-21 06:00", periods=48, freq="15min", tz="Europe/Berlin"),
        )

    def test_without_a_horizon_the_forecast_is_unshaded(
        self, provider, sample_settings_1plane, sunny_weather
    ):
        """None and an empty list give the forecast of a horizon that is never above the sun."""
        plane = sample_settings_1plane.pvforecast.planes[0]
        forecasts = []
        for userhorizon in ([0.0], None, []):
            plane.userhorizon = userhorizon
            forecasts.append(provider._calculate_pvlib_power(sunny_weather.copy()))

        unshaded, *without = forecasts
        assert (unshaded > 0.0).all(axis=None)
        for forecast in without:
            pd.testing.assert_frame_equal(forecast, unshaded)

    def test_each_plane_has_its_own_horizon(
        self, provider, sample_settings_1plane, sunny_weather
    ):
        """A wall takes the direct light of its own plane, exactly while the sun is behind it."""
        weather = sunny_weather
        plane = sample_settings_1plane.pvforecast.planes[0]
        plane.userhorizon = None
        plane.surface_tilt, plane.surface_azimuth = 30, 180

        def power(*userhorizons: list[float] | None) -> pd.Series:
            sample_settings_1plane.pvforecast.planes = [
                plane.model_copy(update={"userhorizon": userhorizon})
                for userhorizon in userhorizons
            ]
            return provider._calculate_pvlib_power(weather.copy())["pv_dc_power"]

        wall_in_the_east = [0.0, 80.0, 80.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        wall_in_the_west = [0.0, 0.0, 0.0, 0.0, 0.0, 80.0, 80.0, 0.0]
        free, walled = power(None), power(wall_in_the_east)
        all_planes = power(wall_in_the_east, None, wall_in_the_west)
        separate_planes = walled + free + power(wall_in_the_west)
        weather["dni"], weather["ghi"] = 0.0, weather["dhi"]
        diffuse = power(None)

        sun = get_solarposition(weather.index, 52.52, 13.405)
        wall = np.interp(sun["azimuth"], [45.0, 90.0, 135.0], [80.0, 80.0, 0.0])
        behind = sun["apparent_elevation"] < wall
        assert behind.iloc[0] and not behind.iloc[-1]
        assert not np.isclose(free, diffuse).any() and (diffuse > 0.0).all()
        pd.testing.assert_series_equal(walled, diffuse.where(behind, free))
        np.testing.assert_allclose(all_planes, separate_planes)

    def test_result_preserves_weather_index(
        self,
        provider,
        sample_settings_1plane,
    ):
        """Returned dataframe shall preserve the weather index."""

        index = pd.date_range(
            "2024-06-21 10:00",
            periods=12,
            freq="15min",
            tz="Europe/Berlin",
        )

        weather = pd.DataFrame(
            {
                "ghi": [500.0] * 12,
                "dni": [450.0] * 12,
                "dhi": [50.0] * 12,
                "temp_air": [22.0] * 12,
                "wind_speed": [2.5] * 12,
                "relative_humidity": [50.0] * 12,
                "precipitable_water": [1.4] * 12,
                "cloud_cover": [15.0] * 12,
            },
            index=index,
        )

        # sanity check on module data
        module = _cec_modules()[sample_settings_1plane.pvforecast.planes[0].module_model]
        assert module["I_o_ref"] > 0
        assert pd.notna(module["a_ref"])
        assert pd.notna(module["R_sh_ref"])

        result = provider._calculate_pvlib_power(weather)

        pd.testing.assert_index_equal(result.index, weather.index)


# ---------------------------------------------------------------------------
# End of the weather data
# ---------------------------------------------------------------------------


class TestWeatherEnd:
    """Behind the last weather value there is no PV forecast."""

    TIMEZONE = "Europe/Berlin"

    @pytest.fixture
    def start(self, config_eos):
        """Hourly weather up to and including the next day 23:00, with 48 h to plan."""
        config_eos.merge_settings_from_dict(
            {
                "general": {"latitude": 50.0, "longitude": 10.0, "timezone": self.TIMEZONE},
                "prediction": {"hours": 48},
                "weather": {"provider": "WeatherImport"},
                "pvforecast": {
                    "provider": "PVForecastPVLib",
                    "planes": [{"surface_tilt": 30, "surface_azimuth": 180, "peakpower": 5.0}],
                },
            }
        )
        start = to_datetime("2026-06-10T22:00:00+02:00", in_timezone=self.TIMEZONE)
        get_ems().set_start_datetime(start)
        yield start

    @staticmethod
    async def _weather(start, hours):
        weather = get_prediction().provider_by_id("WeatherImport")
        await weather.delete_by_datetime()
        for hour in hours:
            await weather.update_value(
                start.start_of("day").add(hours=hour),
                {
                    "weather_temp_air": 20.0,
                    "weather_relative_humidity": 50.0,
                    "weather_preciptable_water": 1.0,
                    "weather_total_clouds": 0.0,
                    "weather_wind_speed": 3.6,
                    "weather_ghi": 0.0,
                    "weather_dhi": 0.0,
                    "weather_dni": 0.0,
                },
            )

    @staticmethod
    def _calculate(df_weather):
        return pd.DataFrame({"pv_dc_power": 0.0, "ac_power": 0.0}, index=df_weather.index)

    @pytest.mark.asyncio
    async def test_no_forecast_behind_the_weather_data(self, start, caplog):
        await self._weather(start, range(48))
        weather_end = start.start_of("day").add(days=2)
        provider = PVForecastPVLib()
        await provider.delete_by_datetime()
        # An older version extrapolated the night to the end of the horizon.
        await provider.update_value(weather_end.add(hours=12), "pvforecast_ac_power", 0.0)
        threads = []

        def calculate(df_weather):
            threads.append(threading.get_ident())
            return self._calculate(df_weather)

        def levels():
            message = "the weather data of 'WeatherImport' end at"
            return {record.levelname for record in caplog.records if message in record.message}

        with patch.object(provider, "_calculate_pvlib_power", side_effect=calculate):
            await provider.update_data()
            assert "WARNING" in levels()
            caplog.clear()
            await provider.update_data()

        series = await provider.key_to_raw_series("pvforecast_ac_power")
        assert to_datetime(series.index[-1]) == weather_end.subtract(minutes=15)
        # The warning is not repeated by every run.
        assert levels() == {"DEBUG"}
        assert threading.get_ident() not in threads
        await provider.delete_by_datetime()

    @pytest.mark.asyncio
    async def test_a_gap_does_not_prolong_the_last_value(self, start, caplog, set_other_timezone):
        """The end is reported in the zone of the location, not in the one of the host."""
        set_other_timezone("America/New_York")
        await self._weather(start, [*range(38), 43])  # until 13:00, and 19:00
        provider = PVForecastPVLib()
        await provider.delete_by_datetime()
        provider._weather_end_reported = None
        with patch.object(provider, "_calculate_pvlib_power", side_effect=self._calculate):
            await provider.update_data()
        series = await provider.key_to_raw_series("pvforecast_ac_power")
        last = to_datetime(series.index[-1])
        await provider.delete_by_datetime()
        assert last == to_datetime("2026-06-11T19:45:00+02:00")
        assert "end at 2026-06-11 20:00:00+02:00, before" in caplog.text

    @pytest_asyncio.fixture
    async def brightsky_prediction(self, start, config_eos):
        """Prediction with BrightSky and 15-minute slots, without records of other tests."""
        config_eos.merge_settings_from_dict(
            {
                "prediction": {"hours": 24},
                "weather": {"provider": "BrightSky"},
                "optimization": {"interval_sec": 900},
            }
        )
        CacheFileStore().clear(clear_all=True)
        prediction = get_prediction()
        providers = [prediction.provider_by_id(name) for name in ("BrightSky", "PVForecastPVLib")]
        for provider in providers:
            await provider.delete_by_datetime()
        yield prediction
        for provider in providers:
            await provider.delete_by_datetime()

    @staticmethod
    def _brightsky_answer(url, **_kwargs):
        """Answer with hourly values from ``date`` up to and including ``last_date``."""
        first, last = (
            pd.Timestamp(moment).tz_convert("UTC") for moment in re.findall(r"date=([^&]+)", url)
        )
        values = {key: 10.0 for key, *_ in WheaterDataBrightSkyMapping}
        weather = [
            values | {"timestamp": hour.isoformat()}
            for hour in pd.date_range(first.ceil("h"), last, freq="h")
        ]
        return Mock(content=json.dumps({"weather": weather}))

    @pytest.mark.parametrize(
        "day",
        [
            "2026-06-10",
            "2026-03-28",  # spring DST change inside the horizon
        ],
    )
    @pytest.mark.asyncio
    async def test_a_cached_answer_covers_the_horizon_of_a_later_run(
        self, brightsky_prediction, day
    ):
        """BrightSky answers up to the requested hour, and the answer is reused for an hour."""

        async def run_at(clock):
            moment = to_datetime(f"{day} {clock}", in_timezone=self.TIMEZONE)
            with patch("pendulum.now", lambda tz=None: moment.in_timezone(tz or self.TIMEZONE)):
                start = get_ems().set_start_datetime(moment)
                await brightsky_prediction.update_data()
            grid = build_time_grid(
                interval_seconds=900,
                horizon_hours=24,
                tail_horizon_hours=0,
                prediction_hours=24,
                start=start,
                observation=moment,
            )
            pv = await read_series(brightsky_prediction, grid, "pvforecast_ac_power", energy=True)
            ones = np.ones(len(pv))
            slice_forecasts(grid, pv, ones, ones, ones)  # raises if a slot has no PV forecast

        with (
            patch("requests.get", side_effect=self._brightsky_answer) as request,
            patch.object(PVForecastPVLib, "_calculate_pvlib_power", side_effect=self._calculate),
        ):
            await run_at("10:59")
            await run_at("11:45")
        assert request.call_count == 1  # the second run used the cached answer

    @pytest.mark.asyncio
    async def test_weather_data_that_ended_before_are_an_error(self, start):
        await self._weather(start.subtract(days=3), range(24))
        provider = PVForecastPVLib()
        with (
            patch.object(provider, "_calculate_pvlib_power", side_effect=self._calculate),
            pytest.raises(ValueError, match="end at"),
        ):
            await provider.update_data()


# ---------------------------------------------------------------------------
# Rebuild of the databases
# ---------------------------------------------------------------------------


class TestDatabaseRebuild:
    """The databases are built again if they were built from other sources."""

    @staticmethod
    def write(path: Path, value: int, fingerprint: str | None = None) -> None:
        """Write a database, with the fingerprint of its sources if there is one."""
        path.write_bytes(bz2.compress(pickle.dumps(pd.DataFrame({"A": [value]}))))
        if fingerprint is not None:
            _cec_fingerprint_path(path).write_text(fingerprint)

    @pytest.fixture
    def path(self, tmp_path) -> Path:
        return tmp_path / "cec_modules.pbz2"

    @pytest.fixture
    def build(self, monkeypatch, path) -> MagicMock:
        """Replace the build: writes a database with the value 2 and the current fingerprint."""
        build = MagicMock(side_effect=lambda: self.write(path, 2, _cec_sources_fingerprint()))
        monkeypatch.setattr(
            "akkudoktoreos.prediction.pvforecastpvlib._update_cec_database", build
        )
        return build

    @pytest.mark.parametrize("fingerprint", [None, "", "of other sources"])
    def test_database_from_other_sources_is_built_again(self, path, build, fingerprint):
        self.write(path, 1, fingerprint)
        # Newer than every source: in a container image those have the time of the image build
        os.utime(path, (time.time() + 1e6, time.time() + 1e6))

        assert _load_cec_database(path)["A"][0] == 2
        assert _load_cec_database(path)["A"][0] == 2
        build.assert_called_once()

    def test_database_from_the_current_sources_is_kept(self, path, build):
        self.write(path, 1, _cec_sources_fingerprint())
        os.utime(path, (0, 0))

        assert _load_cec_database(path)["A"][0] == 1
        build.assert_not_called()

    def test_existing_database_is_used_if_the_build_fails(self, path, build):
        self.write(path, 1)
        build.side_effect = PermissionError("read-only")

        assert _load_cec_database(path)["A"][0] == 1
        assert _load_cec_database(path)["A"][0] == 1
        build.assert_called_once()

    def test_failed_build_without_a_database_is_an_error(self, path, build):
        build.side_effect = PermissionError("read-only")

        with pytest.raises(PermissionError):
            _load_cec_database(path)


# ---------------------------------------------------------------------------
# Custom (EMHASS) database entries
# ---------------------------------------------------------------------------


def _entries(file: str) -> list[str]:
    """Names of the entries of a CSV file."""
    from pvlib.pvsystem import retrieve_sam

    names = list(retrieve_sam(path=str(_CEC_SOURCE_PATH / file)).columns)
    assert names
    return names


MODULES = _entries("emhass_modules.csv")
INVERTERS = _entries("emhass_inverters.csv")


class TestCustomEntries:
    """Entries of emhass_modules.csv and emhass_inverters.csv."""

    @pytest.fixture(scope="class")
    def databases(self, cec_databases_build):
        """The databases built from the source CSV files, and their folder."""
        return cec_databases_build()

    def test_databases_are_current_after_the_build(self, databases):
        """The build stores the fingerprint of its sources with each database."""
        folder = databases[2]
        assert sorted(file.name for file in folder.iterdir()) == [
            "cec_inverters.pbz2",
            "cec_inverters.pbz2.sources",
            "cec_modules.pbz2",
            "cec_modules.pbz2.sources",
        ]
        for name in ("cec_modules.pbz2", "cec_inverters.pbz2"):
            assert _cec_database_current(folder / name)

    @pytest.mark.parametrize("name", MODULES)
    def test_module_reproduces_datasheet_values(self, databases, name):
        """The single diode parameters give the STC values and the temperature coefficient.

        Variants: one per module of the CSV file, each has parameters of its own.
        """
        from pvlib import pvsystem

        params = databases[0][name]

        def at(temp_cell):
            diode = pvsystem.calcparams_cec(
                1000.0,
                temp_cell,
                params["alpha_sc"],
                params["a_ref"],
                params["I_L_ref"],
                params["I_o_ref"],
                params["R_sh_ref"],
                params["R_s"],
                params["Adjust"],
            )
            return pvsystem.singlediode(*diode)

        stc = at(25.0)
        assert stc["p_mp"] == pytest.approx(params["STC"], rel=0.002)
        assert stc["i_mp"] == pytest.approx(params["I_mp_ref"], rel=0.002)
        assert stc["v_mp"] == pytest.approx(params["V_mp_ref"], rel=0.002)
        assert stc["i_sc"] == pytest.approx(params["I_sc_ref"], rel=0.002)
        assert stc["v_oc"] == pytest.approx(params["V_oc_ref"], rel=0.002)
        # The model does not use gamma_pmp, a_ref has to be fitted to it
        gamma = (at(65.0)["p_mp"] / stc["p_mp"] - 1) / 40 * 100
        assert gamma == pytest.approx(params["gamma_pmp"], abs=0.005)

    @pytest.mark.parametrize("name", INVERTERS)
    def test_inverter_efficiency_is_plausible(self, databases, name):
        """An inverter delivers its rated AC power at its rated DC power, with usual losses at any load.

        Variants: one per inverter of the CSV file, each has parameters of its own.
        """
        from pvlib import inverter

        params = databases[1][name]
        p_ac = inverter.sandia(params["Vdco"], params["Pdco"], params)
        assert p_ac == pytest.approx(params["Paco"], rel=0.001)
        assert 0.96 < params["Paco"] / params["Pdco"] < 0.99
        half_load = params["Pdco"] / 2
        p_ac = inverter.sandia(params["Vdco"], half_load, params)
        assert 0.95 < p_ac / half_load < params["Paco"] / params["Pdco"]
        assert params["Mppt_low"] <= params["Vdco"] <= params["Mppt_high"]
