# Test data directory and known migration pairs
import copy
import errno
import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from akkudoktoreos.config import configmigrate
from akkudoktoreos.config.config import ConfigEOS, SettingsEOSDefaults
from akkudoktoreos.config.configmigrate import migrate_config_data
from akkudoktoreos.core.version import __version__

DIR_TESTDATA = Path(__file__).absolute().parent.joinpath("testdata")

MIGRATION_PAIRS = [
    (
        DIR_TESTDATA / "eos_config_minimal_0_1_0.json",
        DIR_TESTDATA / "eos_config_minimal_now.json",
    ),
    (
        DIR_TESTDATA / "eos_config_synthetic_0_1_0.json",
        DIR_TESTDATA / "eos_config_synthetic_now.json",
    ),
    (
        DIR_TESTDATA / "eos_config_unstripped.json",
        DIR_TESTDATA / "eos_config_stripped.json",
    ),
    # Add more pairs here:
    # (DIR_TESTDATA / "old_config_X.json", DIR_TESTDATA / "expected_config_X.json"),
]

# Any sentinel in expected data
_ANY_SENTINEL = "__ANY__"


def _dict_contains(superset: Any, subset: Any, path="") -> list[str]:
    """Recursively verify that all key-value pairs from a subset dictionary or list exist in a superset.

    Supports nested dictionaries and lists. Extra keys in superset are allowed.
    Numeric values (int/float) are compared with tolerance.

    Args:
        superset (Any): The dictionary or list that should contain all items from `subset`.
        subset (Any): The expected dictionary or list.
        path (str, optional): Current nested path used for error reporting. Defaults to "".

    Returns:
        list[str]: A list of strings describing mismatches or missing keys. Empty list if all subset items are present.
    """
    errors = []

    if isinstance(subset, dict) and isinstance(superset, dict):
        for key, sub_value in subset.items():
            full_path = f"{path}/{key}" if path else key
            if key not in superset:
                errors.append(f"Missing key: {full_path}")
                continue
            errors.extend(_dict_contains(superset[key], sub_value, full_path))

    elif isinstance(subset, list) and isinstance(superset, list):
        for i, elem in enumerate(subset):
            if i >= len(superset):
                full_path = f"{path}[{i}]" if path else f"[{i}]"
                errors.append(f"List too short at {full_path}: expected element {elem}")
                continue
            errors.extend(_dict_contains(superset[i], elem, f"{path}[{i}]" if path else f"[{i}]"))

    else:
        # "__ANY__" in expected means "accept whatever value the migration produces"
        if subset == _ANY_SENTINEL:
            return errors
        # Compare values (with numeric tolerance)
        if isinstance(subset, (int, float)) and isinstance(superset, (int, float)):
            if abs(float(subset) - float(superset)) > 1e-6:
                errors.append(f"Value mismatch at {path}: expected {subset}, got {superset}")
        elif subset != superset:
            errors.append(f"Value mismatch at {path}: expected {subset}, got {superset}")

    return errors


class TestConfigMigration:
    """Tests for migrate_config_file()"""

    @pytest.fixture
    def tmp_config_file(self, config_default_dirs) -> Path:
        """Create a temporary valid config file with an invalid version."""
        config_default_dir_user, _, _, _ = config_default_dirs
        config_file_user = config_default_dir_user.joinpath(ConfigEOS.CONFIG_FILE_NAME)

        # Create a default config object (simulates the latest schema)
        default_config = SettingsEOSDefaults()

        # Dump to JSON
        config_json = json.loads(default_config.model_dump_json())

        # Corrupt the version (simulate outdated config)
        config_json["general"]["version"] = "0.0.0-old"

        # Write file
        with config_file_user.open("w", encoding="utf-8") as f:
            json.dump(config_json, f, indent=4)

        return config_file_user


    def test_migrate_config_file_from_invalid_version(self, tmp_config_file: Path):
        """Test that migration updates an outdated config version successfully."""
        backup_file = tmp_config_file.with_suffix(".bak")

        # Run migration
        result = configmigrate.migrate_config_file(tmp_config_file, backup_file)

        # Verify success
        assert result is True, "Migration should succeed even from invalid version."

        # Verify backup exists
        assert backup_file.exists(), "Backup file should be created before migration."

        # Verify version updated
        with tmp_config_file.open("r", encoding="utf-8") as f:
            migrated_data = json.load(f)
        assert migrated_data["general"]["version"] == __version__, \
            "Migrated config should have updated version."

        # Verify it still matches the structure of SettingsEOSDefaults
        new_model = SettingsEOSDefaults(**migrated_data)
        assert isinstance(new_model, SettingsEOSDefaults)

    def test_migrate_config_file_already_current(self, tmp_config_file: Path):
        """Test that a current config file returns True immediately."""
        backup_file = tmp_config_file.with_suffix(".bak")

        # Run migration
        result = configmigrate.migrate_config_file(tmp_config_file, backup_file)
        assert result is True, "Migration should succeed even from invalid version."

        backup_file.unlink()
        assert not backup_file.exists()

        result = configmigrate.migrate_config_file(tmp_config_file, backup_file)
        assert result is True
        assert not backup_file.exists(), "No backup should be made if config is already current."

    def test_migrate_config_file_backs_up_by_copy(self, tmp_config_file: Path) -> None:
        """The backup is a copy of the old file, the migrated file keeps its permissions."""
        tmp_config_file.chmod(0o640)
        mode = stat.S_IMODE(tmp_config_file.stat().st_mode)
        original = tmp_config_file.read_bytes()
        backup_file = tmp_config_file.with_suffix(".bak")

        assert configmigrate.migrate_config_file(tmp_config_file, backup_file) is True

        assert backup_file.read_bytes() == original
        migrated_data = json.loads(tmp_config_file.read_text(encoding="utf-8"))
        assert migrated_data["general"]["version"] == __version__
        assert stat.S_IMODE(tmp_config_file.stat().st_mode) == mode
        assert not list(tmp_config_file.parent.glob("*.tmp"))

    def test_migrate_config_file_failure_keeps_original(
        self, tmp_config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A migration that raises leaves the old file in place and needs no backup."""
        original = tmp_config_file.read_bytes()
        backup_file = tmp_config_file.with_suffix(".bak")
        monkeypatch.setattr(
            configmigrate, "migrate_config_data", Mock(side_effect=RuntimeError("migration failed"))
        )

        assert configmigrate.migrate_config_file(tmp_config_file, backup_file) is False

        assert tmp_config_file.read_bytes() == original
        assert not backup_file.exists()

    def test_migrate_config_file_write_failure_keeps_original(
        self, tmp_config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A migrated configuration that can not be written leaves the old file in place."""
        original = tmp_config_file.read_bytes()
        backup_file = tmp_config_file.with_suffix(".bak")
        monkeypatch.setattr(os, "fsync", Mock(side_effect=OSError("disk full")))

        assert configmigrate.migrate_config_file(tmp_config_file, backup_file) is False

        assert tmp_config_file.read_bytes() == original
        assert not list(tmp_config_file.parent.glob("*.tmp"))

    def test_migrate_config_file_writes_in_place_if_not_replaceable(
        self, tmp_config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A file that can not be replaced, e.g. a single-file bind mount, is written in place."""
        original = tmp_config_file.read_bytes()
        backup_file = tmp_config_file.with_suffix(".bak")
        monkeypatch.setattr(os, "replace", Mock(side_effect=OSError(errno.EBUSY, "busy")))

        assert configmigrate.migrate_config_file(tmp_config_file, backup_file) is True

        assert backup_file.read_bytes() == original
        migrated_data = json.loads(tmp_config_file.read_text(encoding="utf-8"))
        assert migrated_data["general"]["version"] == __version__
        assert not list(tmp_config_file.parent.glob("*.tmp"))

    def test_migrate_config_file_writes_in_place_only_with_backup(
        self, tmp_config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A file that can not be replaced and not be backed up is left as it is."""
        original = tmp_config_file.read_bytes()
        monkeypatch.setattr(os, "replace", Mock(side_effect=OSError(errno.EBUSY, "busy")))
        monkeypatch.setattr(shutil, "copy2", Mock(side_effect=OSError(errno.EACCES, "denied")))

        result = configmigrate.migrate_config_file(
            tmp_config_file, tmp_config_file.with_suffix(".bak")
        )

        assert result is False
        assert tmp_config_file.read_bytes() == original

    def test_migrate_config_file_restores_backup_if_writing_in_place_fails(
        self, tmp_config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        original = tmp_config_file.read_bytes()
        monkeypatch.setattr(os, "replace", Mock(side_effect=OSError(errno.EBUSY, "busy")))
        path_open = Path.open

        def open_full_disk(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if path == tmp_config_file and "w" in mode:
                path_open(path, "w").close()
                raise OSError(errno.ENOSPC, "No space left on device")
            return path_open(path, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", open_full_disk)

        result = configmigrate.migrate_config_file(
            tmp_config_file, tmp_config_file.with_suffix(".bak")
        )

        assert result is False
        assert tmp_config_file.read_bytes() == original

    def test_migrate_config_file_leaves_environment_values_out(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The migrated file holds the migrated content, not values of the environment."""
        monkeypatch.setenv("EOS_ELECPRICE__TIBBER__ACCESS_TOKEN", "test-token")
        monkeypatch.setenv("EOS_SERVER__PORT", "9001")
        config_file = tmp_path / ConfigEOS.CONFIG_FILE_NAME
        config_file.write_text(
            json.dumps({"general": {"version": "0.0.0-old", "latitude": 48.1}}), encoding="utf-8"
        )

        assert configmigrate.migrate_config_file(config_file, tmp_path / "EOS.config.bak")

        migrated_data = json.loads(config_file.read_text(encoding="utf-8"))
        assert migrated_data["general"]["latitude"] == 48.1
        assert "port" not in migrated_data.get("server", {})
        assert "test-token" not in json.dumps(migrated_data)


    @pytest.mark.parametrize("old_file, expected_file", MIGRATION_PAIRS)
    def test_migrate_old_version_config(self, tmp_path: Path, old_file: Path, expected_file: Path):
        """Ensure migration from old → new schema produces the expected output."""
        # --- Prepare temporary working file based on expected file name ---
        working_file = expected_file.with_suffix(".new")
        shutil.copy(old_file, working_file)

        # Backup file path (inside tmp_path to avoid touching repo files)
        backup_file = tmp_path / f"{old_file.stem}.bak"

        failed = False
        try:
            assert working_file.exists(), f"Working config file is missing: {working_file}"

            # --- Perform migration ---
            result = configmigrate.migrate_config_file(working_file, backup_file)

            # --- Assertions ---
            assert result is True, f"Migration failed for {old_file.name}"

            assert configmigrate.mapped_count >= 1, f"No mapped migrations for {old_file.name}"
            assert configmigrate.auto_count >= 1, f"No automatic migrations for {old_file.name}"

            assert len(configmigrate.skipped_paths) <= 3, (
                f"Too many skipped paths in {old_file.name}: {configmigrate.skipped_paths}"
            )

            assert backup_file.exists(), f"Backup file not created for {old_file.name}"

            # --- Compare migrated result with expected output ---
            old_data = json.loads(old_file.read_text(encoding="utf-8"))
            new_data = json.loads(working_file.read_text(encoding="utf-8"))
            expected_data = json.loads(expected_file.read_text(encoding="utf-8"))

            # Check version
            assert new_data["general"]["version"] == __version__, (
                f"Expected version {__version__}, got {new_data['general']['version']}"
            )

            # Recursive subset comparison
            errors = _dict_contains(new_data, expected_data)
            assert not errors, (
                f"Migrated config for {old_file.name} is missing or mismatched fields:\n" +
                "\n".join(errors) + f"\n{new_data}"
            )

            # --- Compare migrated result with migration map ---
            # Ensure all expected mapped fields are actually migrated and correct
            missing_migrations = []
            mismatched_values = []

            for old_path, mapping in configmigrate.MIGRATION_MAP.items():
                if mapping is None:
                    continue  # skip intentionally dropped fields

                # Determine new path (string or tuple)
                new_path = mapping[0] if isinstance(mapping, tuple) else mapping

                # Get value from expected data (if present)
                expected_value = configmigrate._get_json_nested_value(expected_data, new_path)
                if expected_value is None:
                    continue  # new field not present in expected config

                # Check that migration recorded this old path
                if old_path.strip("/") not in configmigrate.migrated_source_paths:
                    missing_migrations.append(f"{old_path} → {new_path}")
                    continue

                # Verify the migrated value matches the expected one
                new_value = configmigrate._get_json_nested_value(new_data, new_path)
                value_errors = _dict_contains(new_value, expected_value, new_path)

                if value_errors:
                    # Check if this mapping uses _KEEP_DEFAULT and the old value was None/missing
                    old_value = configmigrate._get_json_nested_value(old_data, old_path)
                    keep_default = (
                        isinstance(mapping, tuple)
                        and configmigrate._KEEP_DEFAULT in mapping
                    )

                    if keep_default and old_value is None:
                        continue  # acceptable: old was None, new model keeps its default

                    mismatched_values.extend(value_errors)

            assert not missing_migrations, (
                "Some expected migration map entries were not migrated:\n"
                + "\n".join(missing_migrations)
            )
            assert not mismatched_values, (
                "Migrated values differ from expected results:\n"
                + "\n".join(mismatched_values)
            )

            # Validate migrated config with schema
            new_model = SettingsEOSDefaults(**new_data)
            assert isinstance(new_model, SettingsEOSDefaults)

        except Exception:
            # mark failure and re-raise so pytest records the error and the working_file is kept
            failed = True
            raise
        finally:
            # Remove the .new working file only if the test passed (failed == False)
            if not failed and working_file.exists():
                working_file.unlink(missing_ok=True)


class TestDeviceMigration:
    @pytest.mark.parametrize("as_list", [False, True])
    def test_migration_preserves_lcos_and_input(self, as_list):
        battery = {"device_id": "house", "capacity_wh": 12000,
                   "levelized_cost_of_storage_kwh": 0.123}
        raw = {"devices": {"batteries": [battery] if as_list else {"house": battery}}}
        original = copy.deepcopy(raw)
        migrated = migrate_config_data(raw)
        assert migrated.devices.batteries is not None
        assert migrated.devices.batteries["house"].levelized_cost_of_storage_amt_kwh == 0.123
        assert raw == original

    @pytest.mark.parametrize("devices_key", ["batteries", "electric_vehicles"])
    @pytest.mark.parametrize("as_list", [False, True])
    def test_migration_of_legacy_battery_fields(self, devices_key, as_list):
        """Legacy battery fields migrate to the profile based settings."""
        battery = {
            "device_id": "house",
            "capacity_wh": 12000,
            "charging_efficiency": 0.9,
            "discharging_efficiency": 0.9,
            "max_charge_power_w": 3000,
        }
        raw = {"devices": {devices_key: [battery] if as_list else {"house": battery}}}
        migrated = migrate_config_data(raw)
        devices = getattr(migrated.devices, devices_key)
        assert devices is not None
        settings = devices["house"]
        assert settings.profile_adjustment.nominal_capacity_wh == 12000
        # The configured charge power limit of the installation still applies.
        assert settings.profile_adjustment.max_charge_power_w == 3000
        assert settings.effective_max_charge_power_w <= 3000
        dumped = settings.model_dump(exclude_computed_fields=True)
        for legacy in ("capacity_wh", "charging_efficiency", "discharging_efficiency",
                       "max_charge_power_w"):
            assert legacy not in dumped

    def test_migration_writes_former_defaults_of_a_battery_before_profiles(self):
        """Former defaults were left out of files; the battery keeps them."""
        battery = {"device_id": "house", "min_soc_percentage": 10}
        migrated = migrate_config_data({"devices": {"batteries": {"house": battery}}})
        assert migrated.devices.batteries is not None
        adjustment = migrated.devices.batteries["house"].profile_adjustment
        assert adjustment.nominal_capacity_wh == 8000
        assert adjustment.max_charge_power_w == 5000
        # The former charge power limit also limited discharging.
        assert adjustment.max_discharge_power_w == 5000
        assert migrated.devices.batteries["house"].min_soc_percentage == 10

    def test_migration_keeps_the_charge_limit_as_discharge_limit(self):
        """Before battery profiles, max_charge_power_w also capped discharging."""
        battery = {"device_id": "house", "capacity_wh": 8000, "max_charge_power_w": 3000}
        migrated = migrate_config_data({"devices": {"batteries": {"house": battery}}})
        assert migrated.devices.batteries is not None
        settings = migrated.devices.batteries["house"]
        assert settings.profile_adjustment.max_discharge_power_w == 3000
        assert settings.effective_max_discharge_power_w is not None
        assert settings.effective_max_discharge_power_w <= 3000

    def test_migration_logs_no_credentials(self):
        """The values of migrated settings stay out of the log, they may be credentials."""
        from loguru import logger

        messages: list[str] = []
        sink_id = logger.add(lambda message: messages.append(message.record["message"]), level=0)
        try:
            migrate_config_data({"load": {"loadvrm": {"load_vrm_token": "key-12345"}}})
        finally:
            logger.remove(sink_id)

        assert any("Migrated mapped" in message for message in messages)
        assert "key-12345" not in "".join(messages)

    def test_migration_warns_of_rejected_values(self, caplog):
        """A setting that is lost is named, without its value. Unknown keys are no loss."""
        migrate_config_data({"prediction": {"hours": -12345}, "former_section": {"key": 1}})

        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert any("'prediction/hours'" in message for message in warnings)
        assert not any("former_section" in m or "12345" in m for m in warnings)

    @pytest.mark.parametrize(
        "rates, expected",
        [([0.0, 0.375, 1.0], [0.0, 0.375, 1.0]), ([0, 37.5, 100], [0.0, 0.375, 1.0])],
    )
    def test_migration_of_charge_rates(self, rates, expected):
        """The defaults of 0.1.0 were fractions, values of users are percentages."""
        config = migrate_config_data(
            {"optimization": {"ev_available_charge_rates_percent": rates}}
        )
        vehicles = config.devices.electric_vehicles
        assert vehicles is not None
        charge_rates = vehicles["ev0"].charge_rates
        assert charge_rates is not None
        assert list(charge_rates) == expected

    def test_migration_logs_dropped_efficiencies(self):
        """Efficiencies are no setting anymore; dropping them is logged as error."""
        from loguru import logger

        messages: list[str] = []
        sink_id = logger.add(lambda message: messages.append(message.record["message"]), level="ERROR")
        try:
            battery = {
                "device_id": "house",
                "battery_profile": "generic-lfp",
                "charging_efficiency": 0.9,
                "discharging_efficiency": 0.85,
            }
            migrate_config_data({"devices": {"batteries": {"house": battery}}})
        finally:
            logger.remove(sink_id)
        assert len(messages) == 2
        assert all("Battery 'house'" in message for message in messages)
        assert any("'charging_efficiency' 0.9" in message for message in messages)
        assert any("'discharging_efficiency' 0.85" in message for message in messages)

    @pytest.mark.parametrize(
        "legacy_name, adjustment_name",
        [
            ("nominal_capacity_wh", "nominal_capacity_wh"),
            ("max_charge_power_limit_w", "max_charge_power_w"),
            ("max_discharge_power_limit_w", "max_discharge_power_w"),
        ],
    )
    def test_migration_of_interim_profile_fields(self, legacy_name, adjustment_name):
        """Interim fields of the settings with profiles move into the adjustment.

        Such a battery is not from before battery profiles, so it gets no former
        defaults.
        """
        battery = {"device_id": "house", legacy_name: 4000}
        migrated = migrate_config_data({"devices": {"batteries": {"house": battery}}})
        assert migrated.devices.batteries is not None
        adjustment = migrated.devices.batteries["house"].profile_adjustment
        assert getattr(adjustment, adjustment_name) == 4000
        for name, value in adjustment.model_dump().items():
            if name != adjustment_name:
                assert value is None

    def test_migration_of_full_charge_settings(self):
        """Full charge interval and threshold move into the adjustment, chemistry is dropped."""
        battery = {
            "device_id": "house",
            "cell_chemistry": "LFP",
            "full_charge_interval_days": 21,
            "full_charge_detect_percentage": 98,
            "full_charge_soc_percentage": 100,
            "full_charge_allow_grid": True,
        }
        migrated = migrate_config_data({"devices": {"batteries": {"house": battery}}})
        assert migrated.devices.batteries is not None
        settings = migrated.devices.batteries["house"]
        assert settings.profile_adjustment.full_charge_interval_days == 21
        assert settings.profile_adjustment.full_charge_detect_percentage == 98
        assert settings.full_charge_soc_percentage == 100
        assert settings.full_charge_allow_grid is True
        dumped = settings.model_dump(exclude_computed_fields=True)
        for legacy in ("cell_chemistry", "full_charge_interval_days",
                       "full_charge_detect_percentage"):
            assert legacy not in dumped

    def test_migration_drops_home_assistant_config_path_of_cell_chemistry(self):
        raw = {
            "adapter": {
                "homeassistant": {
                    "config_entity_ids": {
                        "devices/batteries/house/cell_chemistry": "sensor.chemistry",
                        "devices/batteries/house/full_charge_interval_days": "sensor.interval",
                    }
                }
            }
        }
        migrated = migrate_config_data(raw)
        assert migrated.adapter.homeassistant.config_entity_ids == {
            "devices/batteries/house/profile_adjustment/full_charge_interval_days": (
                "sensor.interval"
            ),
        }

    def test_migration_maps_a_charge_limit_entity_to_both_limits(self):
        """Before battery profiles, one max_charge_power_w entity also capped discharging."""
        raw = {
            "adapter": {
                "homeassistant": {
                    "config_entity_ids": {
                        "devices/batteries/house/max_charge_power_w": "sensor.limit",
                        "devices/batteries/garage/max_charge_power_w": "sensor.charge",
                        "devices/batteries/garage/profile_adjustment/max_discharge_power_w": (
                            "sensor.discharge"
                        ),
                    }
                }
            }
        }
        migrated = migrate_config_data(raw)
        assert migrated.adapter.homeassistant.config_entity_ids == {
            "devices/batteries/house/profile_adjustment/max_charge_power_w": "sensor.limit",
            "devices/batteries/house/profile_adjustment/max_discharge_power_w": "sensor.limit",
            "devices/batteries/garage/profile_adjustment/max_charge_power_w": "sensor.charge",
            "devices/batteries/garage/profile_adjustment/max_discharge_power_w": (
                "sensor.discharge"
            ),
        }

    def test_migration_logs_dropped_inverter_efficiencies_as_error(self):
        """Like battery efficiencies, dropped inverter efficiencies are logged as error."""
        from loguru import logger

        messages: list[str] = []
        sink_id = logger.add(lambda message: messages.append(message.record["message"]), level="ERROR")
        try:
            inverter = {
                "device_id": "inv1",
                "inverter_profile": "generic-hybrid",
                "max_power_w": 8000,
                "dc_to_ac_efficiency_curve": [[0.1, 0.9], [1.0, 0.97]],
            }
            migrate_config_data({"devices": {"inverters": {"inv1": inverter}}})
        finally:
            logger.remove(sink_id)
        assert len(messages) == 1
        assert "Inverter 'inv1'" in messages[0]
        assert "dc_to_ac_efficiency_curve" in messages[0]

    def test_migration_of_legacy_inverter_fields(self):
        """All inverter settings move into the adjustment."""
        inverter = {
            "device_id": "inv1",
            "max_power_w": 8000,
            "max_ac_charge_power_w": 3000,
            "ac_to_dc_efficiency": 0.95,
            "dc_to_ac_efficiency": 0.96,
            "dc_to_ac_efficiency_curve": [[0.1, 0.9], [1.0, 0.96]],
            "ac_charge_limits_total_charge": True,
            "battery_id": "bat1",
        }
        migrated = migrate_config_data({"devices": {"inverters": {"inv1": inverter}}})
        assert migrated.devices.inverters is not None
        settings = migrated.devices.inverters["inv1"]
        assert settings.profile_adjustment.nominal_power_w == 8000
        assert settings.profile_adjustment.max_ac_charge_power_w == 3000
        assert settings.profile_adjustment.max_power_w is None
        assert settings.profile_adjustment.ac_to_dc_efficiency == 0.95
        assert settings.profile_adjustment.dc_to_ac_efficiency_curve == [(0.1, 0.9), (1.0, 0.96)]
        assert settings.profile_adjustment.ac_charge_limits_total_charge is True
        assert settings.battery_id == "bat1"
        dumped = settings.model_dump(exclude_computed_fields=True)
        for legacy in ("max_power_w", "max_ac_charge_power_w", "ac_to_dc_efficiency",
                       "dc_to_ac_efficiency", "dc_to_ac_efficiency_curve",
                       "ac_charge_limits_total_charge"):
            assert legacy not in dumped

    def test_migration_keeps_ac_charging_disabled(self):
        """A legacy AC→DC efficiency of 0 disabled AC charging."""
        inverter = {"device_id": "inv1", "max_power_w": 8000, "ac_to_dc_efficiency": 0.0}
        migrated = migrate_config_data({"devices": {"inverters": [inverter]}})
        assert migrated.devices.inverters is not None
        inverter_settings = migrated.devices.inverters["inv1"]
        assert inverter_settings.profile_adjustment.ac_to_dc_efficiency == 0
        assert inverter_settings.effective_max_ac_charge_power_w == 0

    def test_migration_keeps_present_inverter_adjustment(self):
        inverter = {
            "device_id": "inv1",
            "max_power_w": 8000,
            "profile_adjustment": {"nominal_power_w": 6000},
        }
        migrated = migrate_config_data({"devices": {"inverters": {"inv1": inverter}}})
        assert migrated.devices.inverters is not None
        assert migrated.devices.inverters["inv1"].profile_adjustment.nominal_power_w == 6000

    def test_migration_of_inverter_home_assistant_config_paths(self):
        raw = {
            "adapter": {
                "homeassistant": {
                    "config_entity_ids": {
                        "devices/inverters/inv1/max_power_w": "sensor.inverter_power",
                        "devices/inverters/inv1/dc_to_ac_efficiency": "sensor.efficiency",
                        "devices/inverters/inv1/battery_id": "sensor.battery",
                    }
                }
            }
        }
        migrated = migrate_config_data(raw)
        assert migrated.adapter.homeassistant.config_entity_ids == {
            "devices/inverters/inv1/profile_adjustment/nominal_power_w": "sensor.inverter_power",
            "devices/inverters/inv1/profile_adjustment/dc_to_ac_efficiency": "sensor.efficiency",
            "devices/inverters/inv1/battery_id": "sensor.battery",
        }

    def test_migration_keeps_a_migrated_battery(self):
        """A battery in the current layout is not changed, e.g. on a version bump."""
        battery = {
            "device_id": "house",
            "battery_profile": "my-battery",
            "profile_adjustment": {"max_discharge_power_w": 3000},
        }
        migrated = migrate_config_data({"devices": {"batteries": {"house": battery}}})
        assert migrated.devices.batteries is not None
        settings = migrated.devices.batteries["house"]
        assert settings.battery_profile == "my-battery"
        assert settings.profile_adjustment.max_discharge_power_w == 3000
        assert settings.profile_adjustment.nominal_capacity_wh is None
        assert settings.profile_adjustment.max_charge_power_w is None

    @pytest.mark.parametrize(
        "legacy_name, adjustment_name",
        [
            ("capacity_wh", "nominal_capacity_wh"),
            ("max_charge_power_w", "max_charge_power_w"),
            ("nominal_capacity_wh", "nominal_capacity_wh"),
            ("max_charge_power_limit_w", "max_charge_power_w"),
        ],
    )
    def test_migration_keeps_present_adjustment(self, legacy_name, adjustment_name):
        """A value already in the profile adjustment wins over its legacy field."""
        battery = {
            "device_id": "house",
            legacy_name: 12000,
            "profile_adjustment": {adjustment_name: 10000},
        }
        migrated = migrate_config_data({"devices": {"batteries": {"house": battery}}})
        assert migrated.devices.batteries is not None
        adjustment = migrated.devices.batteries["house"].profile_adjustment
        assert getattr(adjustment, adjustment_name) == 10000

    def test_migration_of_home_assistant_config_paths(self):
        """Config paths of moved battery fields follow them into the adjustment."""
        raw = {
            "adapter": {
                "homeassistant": {
                    "config_entity_ids": {
                        "devices/batteries/house/capacity_wh": "sensor.capacity",
                        "devices/electric_vehicles/car/max_charge_power_w": "sensor.ev_limit",
                        "devices/batteries/house/charging_efficiency": "sensor.efficiency",
                        "devices/batteries/house/min_soc_percentage": "sensor.min_soc",
                        "general/latitude": "sensor.latitude",
                    }
                }
            }
        }
        migrated = migrate_config_data(raw)
        assert migrated.adapter.homeassistant.config_entity_ids == {
            "devices/batteries/house/profile_adjustment/nominal_capacity_wh": "sensor.capacity",
            "devices/electric_vehicles/car/profile_adjustment/max_charge_power_w": (
                "sensor.ev_limit"
            ),
            # The former charge limit also capped discharging.
            "devices/electric_vehicles/car/profile_adjustment/max_discharge_power_w": (
                "sensor.ev_limit"
            ),
            "devices/batteries/house/profile_adjustment/charge_efficiency": "sensor.efficiency",
            "devices/batteries/house/min_soc_percentage": "sensor.min_soc",
            "general/latitude": "sensor.latitude",
        }

    def test_migration_of_home_assistant_config_paths_with_list_positions(self) -> None:
        """Devices were lists: config paths with a list position follow the device id."""
        raw = {
            "devices": {
                "batteries": [{"device_id": "battery1", "capacity_wh": 10000}],
                # No device_id: the device migrates to the key "ev0".
                "electric_vehicles": [{"capacity_wh": 60000}],
                "inverters": [{"device_id": "inverter1", "max_power_w": 8000}],
                "home_appliances": [
                    {"device_id": "dishwasher", "consumption_wh": 2000, "duration_h": 3},
                ],
            },
            "adapter": {
                "homeassistant": {
                    "config_entity_ids": {
                        "devices/batteries/0/capacity_wh": "input_number.capacity",
                        "devices/batteries/0/min_soc_percentage": "input_number.min_soc",
                        "devices/batteries/0/max_charge_power_w": "input_number.charge_limit",
                        "devices/electric_vehicles/0/min_soc_percentage": "input_number.ev_min_soc",
                        "devices/inverters/0/max_power_w": "input_number.inverter_power",
                        "devices/home_appliances/0/consumption_wh": "input_number.dishwasher_wh",
                        # Already addressed by device id.
                        "devices/batteries/battery1/max_soc_percentage": "input_number.max_soc",
                    }
                }
            },
        }
        migrated = migrate_config_data(raw)
        entity_ids = migrated.adapter.homeassistant.config_entity_ids
        assert entity_ids == {
            "devices/batteries/battery1/profile_adjustment/nominal_capacity_wh": (
                "input_number.capacity"
            ),
            "devices/batteries/battery1/min_soc_percentage": "input_number.min_soc",
            "devices/batteries/battery1/profile_adjustment/max_charge_power_w": (
                "input_number.charge_limit"
            ),
            "devices/batteries/battery1/profile_adjustment/max_discharge_power_w": (
                "input_number.charge_limit"
            ),
            "devices/electric_vehicles/ev0/min_soc_percentage": "input_number.ev_min_soc",
            "devices/inverters/inverter1/profile_adjustment/nominal_power_w": (
                "input_number.inverter_power"
            ),
            "devices/home_appliances/dishwasher/consumption_wh": "input_number.dishwasher_wh",
            "devices/batteries/battery1/max_soc_percentage": "input_number.max_soc",
        }
        # Every path names an existing setting, as the Home Assistant adapter requires.
        assert entity_ids is not None
        for path in entity_ids:
            migrated.get_nested_value(path)

    def test_migration_keeps_home_assistant_config_paths_of_device_maps(self) -> None:
        """Device maps are keyed by device id already, also when an id looks like a position."""
        raw = {
            "devices": {"batteries": {"0": {"device_id": "0", "min_soc_percentage": 10}}},
            "adapter": {
                "homeassistant": {
                    "config_entity_ids": {
                        "devices/batteries/0/min_soc_percentage": "input_number.min_soc",
                    }
                }
            },
        }
        migrated = migrate_config_data(raw)
        assert migrated.adapter.homeassistant.config_entity_ids == {
            "devices/batteries/0/min_soc_percentage": "input_number.min_soc",
        }

    def test_migration_warns_about_a_home_assistant_config_path_without_device(self) -> None:
        """A list position without a device is kept and named in a warning."""
        from loguru import logger

        raw = {
            "devices": {"batteries": [{"device_id": "battery1"}]},
            "adapter": {
                "homeassistant": {
                    "config_entity_ids": {
                        "devices/batteries/1/min_soc_percentage": "input_number.min_soc",
                        "devices/electric_vehicles/0/min_soc_percentage": "input_number.ev",
                    }
                }
            },
        }
        messages: list[str] = []
        sink_id = logger.add(
            lambda message: messages.append(message.record["message"]), level="WARNING"
        )
        try:
            migrated = migrate_config_data(raw)
        finally:
            logger.remove(sink_id)
        assert migrated.adapter.homeassistant.config_entity_ids == {
            "devices/batteries/1/min_soc_percentage": "input_number.min_soc",
            "devices/electric_vehicles/0/min_soc_percentage": "input_number.ev",
        }
        assert any("devices/batteries/1/min_soc_percentage" in m for m in messages)
        assert any("devices/electric_vehicles/0/min_soc_percentage" in m for m in messages)

    def test_migration_prefers_the_home_assistant_config_path_with_list_position(self) -> None:
        """With device lists only the list position addressed a device; it wins over the id."""
        raw = {
            "devices": {"batteries": [{"device_id": "battery1"}]},
            "adapter": {
                "homeassistant": {
                    "config_entity_ids": {
                        "devices/batteries/battery1/min_soc_percentage": "input_number.by_id",
                        "devices/batteries/0/min_soc_percentage": "input_number.by_position",
                    }
                }
            },
        }
        migrated = migrate_config_data(raw)
        assert migrated.adapter.homeassistant.config_entity_ids == {
            "devices/batteries/battery1/min_soc_percentage": "input_number.by_position",
        }

    def test_migrate_config_file_keeps_charge_power_limit(self, tmp_path: Path):
        """The legacy charge power limit survives the file migration."""
        config_file = tmp_path / "EOS.config.json"
        battery = {"device_id": "house", "capacity_wh": 12000, "max_charge_power_w": 3000}
        config_file.write_text(
            json.dumps(
                {
                    "general": {"version": "0.0.0-old"},
                    "devices": {"batteries": {"house": battery}},
                }
            ),
            encoding="utf-8",
        )

        assert configmigrate.migrate_config_file(config_file, tmp_path / "EOS.config.bak")

        migrated = json.loads(config_file.read_text(encoding="utf-8"))
        house = migrated["devices"]["batteries"]["house"]
        assert house["profile_adjustment"] == {
            "nominal_capacity_wh": 12000,
            "max_charge_power_w": 3000,
            "max_discharge_power_w": 3000,
            "charge_efficiency": 0.88,
            "discharge_efficiency": 0.88,
        }
        assert "max_charge_power_w" not in house
        assert "capacity_wh" not in house


class TestKeyMapsById:
    """A device or zone whose map key differs from its id moves to the key of its id."""

    # (section, map name, id field, the other fields an entry needs)
    MAPS = [
        ("devices", "batteries", "device_id", {}),
        ("devices", "electric_vehicles", "device_id", {}),
        ("devices", "inverters", "device_id", {}),
        ("devices", "home_appliances", "device_id", {"consumption_wh": 1500, "duration_h": 2}),
        ("devices", "heat_sources", "device_id", {"max_electric_power_w": 3000}),
        ("thermal", "zones", "zone_id", {}),
    ]

    @staticmethod
    def _warnings_of(raw: dict[str, Any]) -> tuple[Any, list[str]]:
        """Migrate *raw* and return the settings with the warnings that were logged."""
        from loguru import logger

        messages: list[str] = []
        sink_id = logger.add(
            lambda message: messages.append(message.record["message"]), level="WARNING"
        )
        try:
            migrated = migrate_config_data(raw)
        finally:
            logger.remove(sink_id)
        return migrated, messages

    def test_migrate_config_file_of_issue_1669(self, tmp_path: Path) -> None:
        """The battery is stored as "Sungrow SBR096" with the device_id "battery1"."""
        config_file = tmp_path / "EOS.config.json"
        config_file.write_text(
            json.dumps(
                {
                    "devices": {
                        "batteries": {
                            "Sungrow SBR096": {
                                "device_id": "battery1",
                                "battery_profile": "Sungrow_SBR096",
                                "min_soc_percentage": 10,
                            }
                        },
                        "inverters": {"inverter1": {"device_id": "inverter1", "battery_id": "battery1"}},
                    },
                    "adapter": {
                        "homeassistant": {
                            "config_entity_ids": {
                                "devices/batteries/Sungrow SBR096/min_soc_percentage": "input_number.min_soc",
                            },
                            "device_measurement_entity_ids": {
                                "Sungrow SBR096-charge-power-w": "sensor.battery_charging_power",
                            },
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        assert configmigrate.migrate_config_file(config_file, tmp_path / "EOS.config.bak")

        migrated = json.loads(config_file.read_text(encoding="utf-8"))
        assert migrated["general"]["version"] == __version__
        batteries = migrated["devices"]["batteries"]
        assert list(batteries) == ["battery1"]
        assert batteries["battery1"]["device_id"] == "battery1"
        assert batteries["battery1"]["battery_profile"] == "Sungrow_SBR096"
        # What other settings refer to stays as it is.
        assert migrated["devices"]["inverters"]["inverter1"]["battery_id"] == "battery1"
        assert migrated["adapter"]["homeassistant"]["config_entity_ids"] == {
            "devices/batteries/battery1/min_soc_percentage": "input_number.min_soc"
        }

    @pytest.mark.parametrize(("section", "name", "id_field", "fields"), MAPS)
    def test_migration_moves_an_entry_to_the_key_of_its_id(
        self, section: str, name: str, id_field: str, fields: dict[str, Any]
    ) -> None:
        raw = {
            section: {
                name: {
                    "old name": {id_field: "the-id", **fields},
                    "kept": {id_field: "kept", **fields},
                    "no id": dict(fields),
                }
            }
        }
        original = copy.deepcopy(raw)

        migrated, messages = self._warnings_of(raw)

        entries = getattr(getattr(migrated, section), name)
        assert list(entries) == ["the-id", "kept", "no id"]
        assert [getattr(entry, id_field) for entry in entries.values()] == [
            "the-id",
            "kept",
            "no id",
        ]
        assert raw == original
        assert len(messages) == 1
        assert "'old name'" in messages[0]
        assert "'the-id'" in messages[0]
        assert f"{section}/{name}" in messages[0]

    def test_migration_keeps_matching_keys_without_warning(self) -> None:
        raw = {"devices": {"batteries": {"battery1": {"device_id": "battery1"}}}}

        migrated, messages = self._warnings_of(raw)

        assert migrated.devices.batteries is not None
        assert list(migrated.devices.batteries) == ["battery1"]
        assert messages == []

    def test_migration_exchanges_the_keys_of_two_devices(self) -> None:
        """The ids are unique, so devices that have each other's key can change places."""
        raw = {
            "devices": {
                "batteries": {
                    "house": {"device_id": "garage", "min_soc_percentage": 10},
                    "garage": {"device_id": "house", "min_soc_percentage": 20},
                }
            }
        }

        migrated, _ = self._warnings_of(raw)

        assert migrated.devices.batteries is not None
        assert migrated.devices.batteries["garage"].min_soc_percentage == 10
        assert migrated.devices.batteries["house"].min_soc_percentage == 20

    @pytest.mark.parametrize(
        "entries",
        [
            # Both entries have the device_id "house".
            {"first": {"device_id": "house"}, "second": {"device_id": "house"}},
            # The device_id of the first is the key of the second.
            {"first": {"device_id": "second"}, "second": {}},
        ],
    )
    def test_migration_names_both_entries_with_the_same_id(
        self, entries: dict[str, Any]
    ) -> None:
        raw = {"devices": {"batteries": entries}}

        with pytest.raises(ValueError, match=r"devices/batteries: .*'first'.* 'second'") as error:
            migrate_config_data(raw)

        assert "device_id" in str(error.value)

    def test_migration_names_both_zones_with_the_same_id(self) -> None:
        raw = {"thermal": {"zones": {"a": {"zone_id": "living"}, "b": {"zone_id": "living"}}}}

        with pytest.raises(ValueError, match=r"thermal/zones: .*'a'.* 'b'.*zone_id 'living'"):
            migrate_config_data(raw)

    def test_migration_leaves_entries_that_are_no_settings_to_the_validation(self) -> None:
        raw = {"devices": {"batteries": {"battery1": "no settings"}}}

        with pytest.raises(ValueError, match="Device settings must be an object"):
            migrate_config_data(raw)

    def test_migration_renames_home_assistant_config_paths_of_a_moved_entry(self) -> None:
        raw = {
            "devices": {
                "batteries": {"old": {"device_id": "battery1"}},
                "inverters": {"old": {"device_id": "inverter1", "battery_id": "battery1"}},
            },
            "adapter": {
                "homeassistant": {
                    "config_entity_ids": {
                        "devices/batteries/old/min_soc_percentage": "input_number.min_soc",
                        "devices/inverters/old/battery_id": "input_text.battery",
                        # The key "old" is in use by two maps: only the paths of a moved entry change.
                        "devices/home_appliances/old/consumption_wh": "input_number.wh",
                        "general/latitude": "sensor.latitude",
                    }
                }
            },
        }

        migrated = migrate_config_data(raw)

        assert migrated.adapter.homeassistant.config_entity_ids == {
            "devices/home_appliances/old/consumption_wh": "input_number.wh",
            "general/latitude": "sensor.latitude",
            "devices/batteries/battery1/min_soc_percentage": "input_number.min_soc",
            "devices/inverters/inverter1/battery_id": "input_text.battery",
        }

    def test_migration_warns_about_measurement_keys_with_the_old_key(self) -> None:
        raw = {
            "devices": {"batteries": {"Sungrow SBR096": {"device_id": "battery1"}}},
            "adapter": {
                "homeassistant": {
                    "device_measurement_entity_ids": {
                        "Sungrow SBR096-charge-power-w": "sensor.charge",
                        "Sungrow SBR096-soc-factor": "sensor.soc",
                        "battery1-discharge-power-w": "sensor.discharge",
                    }
                }
            },
        }

        migrated, messages = self._warnings_of(raw)

        # The keys are kept: another device may own a key that starts with the same name.
        assert migrated.adapter.homeassistant.device_measurement_entity_ids == (
            raw["adapter"]["homeassistant"]["device_measurement_entity_ids"]
        )
        warning = next(m for m in messages if "device_measurement_entity_ids" in m)
        assert "Sungrow SBR096-charge-power-w" in warning
        assert "Sungrow SBR096-soc-factor" in warning
        assert "battery1-discharge-power-w" not in warning
        assert "'battery1'" in warning


class TestSlashKeyedDictMigration:
    """Dict entries whose keys contain '/' must survive migration unchanged."""

    ENTITY_IDS = {
        "devices/electric_vehicles/ev11/max_soc_percentage": "sensor.ev_max_soc",
        "devices/electric_vehicles/ev11/min_soc_deadline_datetime": "sensor.ev_departure",
        "devices/electric_vehicles/ev11/min_soc_percentage": "sensor.ev_target_soc",
    }

    def test_migrate_config_data_keeps_slash_keys(self):
        raw = {"adapter": {"homeassistant": {"config_entity_ids": dict(self.ENTITY_IDS)}}}
        migrated = migrate_config_data(raw)
        assert migrated.adapter.homeassistant.config_entity_ids == self.ENTITY_IDS
        assert not any(p.startswith("adapter/homeassistant") for p in configmigrate.skipped_paths)

    def test_migrate_config_file_keeps_slash_keys(self, config_default_dirs):
        config_default_dir_user, _, _, _ = config_default_dirs
        config_file = config_default_dir_user.joinpath(ConfigEOS.CONFIG_FILE_NAME)
        config_file.write_text(
            json.dumps(
                {
                    "general": {"version": "0.0.0-old"},
                    "adapter": {"homeassistant": {"config_entity_ids": self.ENTITY_IDS}},
                }
            ),
            encoding="utf-8",
        )

        assert configmigrate.migrate_config_file(config_file, config_file.with_suffix(".bak"))

        migrated = json.loads(config_file.read_text(encoding="utf-8"))
        assert migrated["general"]["version"] == __version__
        assert migrated["adapter"]["homeassistant"]["config_entity_ids"] == self.ENTITY_IDS


@pytest.mark.parametrize("kind", ["air", "water"])
def test_migration_adds_the_kind_of_a_heat_distribution(kind: str) -> None:
    """EOS up to 0.4.2 left it out of the file, and could not read the file any more."""
    bounds = {"min_temperature_c": 5.0, "max_temperature_c": 60.0}
    distribution = {
        "air": {
            "air_capacity_j_per_k": 100000.0,
            "air_temperature_bounds": bounds,
            "fan_levels": [{"level_id": "low", "conductance_w_per_k": 100.0}],
            "default_fan_level_id": "low",
        },
        "water": {
            "emitter_type": "radiator",
            "water_capacity_j_per_k": 100000.0,
            "emitter_capacity_j_per_k": 100000.0,
            "water_to_emitter_conductance_w_per_k": 100.0,
            "emitter_to_room_conductance_w_per_k": 100.0,
            "water_temperature_bounds": bounds,
            "emitter_temperature_bounds": bounds,
        },
    }[kind]
    data = {"thermal": {"zones": {"living": {"distribution": distribution}, "bath": {}}}}
    before = copy.deepcopy(data)
    zones = migrate_config_data(data).thermal.zones
    assert zones["living"].distribution is not None
    assert zones["living"].distribution.kind == kind
    assert zones["bath"].distribution is None
    assert data == before
