import importlib.util
import subprocess
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any, Callable, Optional, cast
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch

import pytest
import yaml

import akkudoktoreos.adapter.homeassistant as homeassistant_module
from akkudoktoreos.adapter.dispatch import active_instruction_states
from akkudoktoreos.adapter.homeassistant import (
    HomeAssistantAdapter,
    convert_to_expected_unit,
)
from akkudoktoreos.adapter.mqtt import MQTTAdapter
from akkudoktoreos.adapter.nodered import NodeREDAdapter
from akkudoktoreos.config.configsecrets import SETTING_NAME
from akkudoktoreos.core.emplan import (
    DDBCInstruction,
    EnergyManagementInstruction,
    EnergyManagementPlan,
    FRBCInstruction,
)
from akkudoktoreos.core.ems import EnergyManagementStage
from akkudoktoreos.measurement.measurement import MeasurementChannelSettings
from akkudoktoreos.utils.datetimeutil import to_datetime


class TestHomeAssistantAddon:
    """Tests to ensure the repository root is a valid Home Assistant add-on.
    Simulates the Home Assistant Supervisor's expectations.
    """

    @property
    def root(self):
        """Repository root (repo == addon)."""
        return Path(__file__).resolve().parent.parent

    def test_config_yaml_exists(self):
        """Ensure config.yaml exists in the repo root."""
        cfg_path = self.root / "config.yaml"
        assert cfg_path.is_file(), "config.yaml must exist in repository root."

    def test_config_yaml_loadable(self):
        """Verify that config.yaml parses and contains required fields."""
        cfg_path = self.root / "config.yaml"
        with open(cfg_path) as f:
            cfg = yaml.safe_load(f)

        required_fields = ["name", "version", "slug", "description", "arch"]
        for field in required_fields:
            assert field in cfg, f"Missing required field '{field}' in config.yaml."

        # Additional validation
        assert isinstance(cfg["arch"], list), "arch must be a list"
        assert len(cfg["arch"]) > 0, "arch list cannot be empty"

        # A database that EOS writes to during the copy can be damaged in the backup. The
        # Supervisor runs the commands in the add-on; a cold backup would ignore them.
        assert cfg.get("backup", "hot") == "hot"
        for key, action in (("backup_pre", "pause"), ("backup_post", "resume")):
            python, option, module, argument = cfg[key].split()
            assert (python, option, argument) == ("python", "-m", action)
            assert importlib.util.find_spec(module) is not None

        # The Supervisor matches the end of the host path, e.g. .../addons/data/<slug>/cache.
        # EOS can create only the cache again. The output can hold the only PV learning archive.
        data = PurePosixPath("/data/addons/data/a0d7b954_eos")
        excluded = {
            folder
            for folder in ("cache", "config", "db", "options.json", "output")
            if any((data / folder).match(pattern) for pattern in cfg["backup_exclude"])
        }
        # The Supervisor writes options.json at every start, with the resolved secrets.
        assert excluded == {"cache", "options.json"}

        assert cfg["options"] == {"env": []}
        entry = cfg["schema"]["env"][0]
        assert entry == {"name": f"match(^{SETTING_NAME.pattern}$)", "value": "password"}

        print("✓ config.yaml valid:")
        print(f"  Name: {cfg['name']}")
        print(f"  Version: {cfg['version']}")
        print(f"  Slug: {cfg['slug']}")
        print(f"  Architectures: {', '.join(cfg['arch'])}")

    def test_readme_exists(self):
        """Ensure README.md exists and is not empty."""
        readme_path = self.root / "README.md"
        assert readme_path.is_file(), "README.md must exist in the repository root."

        content = readme_path.read_text(encoding="utf-8")
        assert len(content.strip()) > 0, "README.md is empty"

        print(f"✓ README.md exists ({len(content)} bytes)")

    def test_docs_md_exists(self):
        """Ensure DOCS.md exists in the repo root (for Home Assistant add-on documentation)."""
        docs_path = self.root / "DOCS.md"
        assert docs_path.is_file(), (
            "DOCS.md must exist in the repository root for add-on documentation."
        )

        content = docs_path.read_text(encoding="utf-8")
        assert len(content.strip()) > 0, "DOCS.md is empty"

        print(f"✓ DOCS.md exists ({len(content)} bytes)")

    @pytest.mark.docker
    def test_dockerfile_exists(self):
        """Ensure Dockerfile exists in the repo root and has basic structure."""
        dockerfile = self.root / "Dockerfile"
        assert dockerfile.is_file(), "Dockerfile must exist in repository root."

        content = dockerfile.read_text()

        # Check for FROM statement
        assert "FROM" in content, "Dockerfile must contain FROM statement"

        # Check for common add-on patterns
        if "ARG BUILD_FROM" in content:
            print("✓ Dockerfile uses Home Assistant build args")

        print("✓ Dockerfile exists and has valid structure")

    @pytest.mark.docker
    def test_docker_build_context_valid(self):
        """Validate the build context and Python runtime in the resulting image.

        This takes longer than one second because it builds and runs a real Docker image.
        """
        # Check if Docker is available
        try:
            subprocess.run(["docker", "--version"], capture_output=True, check=True)
        except (FileNotFoundError, subprocess.CalledProcessError):
            pytest.skip("Docker not found or not running")

        cmd = [
            "docker",
            "build",
            "-t",
            "ha-addon-test:latest",
            str(self.root),
        ]

        print(f"\nBuilding Docker image from: {self.root}")

        try:
            result = subprocess.run(
                cmd, check=True, capture_output=True, text=True, cwd=str(self.root)
            )
            print("✓ Docker build successful")
            if result.stdout:
                print("\nBuild output (last 20 lines):")
                print("\n".join(result.stdout.splitlines()[-20:]))
        except subprocess.CalledProcessError as e:
            print("\n✗ Docker build failed")
            print("\nSTDOUT:")
            print(e.stdout)
            print("\nSTDERR:")
            print(e.stderr)
            pytest.fail(
                f"Docker build failed with exit code {e.returncode}. "
                "This simulates a Supervisor build failure."
            )

        runtime = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "ha-addon-test:latest",
                "python",
                "-c",
                "import platform, akkudoktoreos; print(platform.python_version())",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        python_version = next(
            line.partition("=")[2].strip()
            for line in (self.root / ".env").read_text(encoding="utf-8").splitlines()
            if line.partition("=")[0].strip() == "PYTHON_VERSION"
        )
        assert runtime.stdout.strip() == python_version
        assert python_version.startswith(
            (self.root / ".python-version").read_text(encoding="utf-8").strip() + "."
        )

    @pytest.mark.docker
    def test_addon_builder_validation(self, is_finalize: bool):
        """Validate add-on can be built using Home Assistant's builder tool.

        This is the closest to what Supervisor does when installing an add-on.
        """
        if not is_finalize:
            pytest.skip("Skipping add-on builder validation test — not full run")

        # Check if Docker is available
        try:
            subprocess.run(["docker", "--version"], capture_output=True, check=True)
        except (FileNotFoundError, subprocess.CalledProcessError):
            pytest.skip("Docker not found or not running")

        print(f"\nValidating add-on with builder: {self.root}")

        # Read config to get architecture info
        cfg_path = self.root / "config.yaml"
        with open(cfg_path) as f:
            cfg = yaml.safe_load(f)

        # Detect host architecture
        import platform

        machine = platform.machine().lower()

        # Map Python's platform names to Home Assistant architectures
        arch_map = {
            "x86_64": "amd64",
            "amd64": "amd64",
            "aarch64": "aarch64",
            "arm64": "aarch64",
            "armv7l": "armv7",
            "armv7": "armv7",
        }

        host_arch = arch_map.get(machine, "amd64")

        # Check if config supports this architecture
        if host_arch not in cfg["arch"]:
            pytest.skip(
                f"Add-on doesn't support host architecture {host_arch}. "
                f"Supported: {', '.join(cfg['arch'])}"
            )

        print(f"Using builder for architecture: {host_arch}")

        # The builder expects specific arguments for building
        builder_image = f"ghcr.io/home-assistant/{host_arch}-builder:latest"
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--privileged",
                "-v",
                f"{self.root}:/data",
                "-v",
                "/var/run/docker.sock:/var/run/docker.sock",
                builder_image,
                "--generic",
                cfg["version"],
                "--target",
                "/data",
                f"--{host_arch}",
                "--test",
            ],
            capture_output=True,
            text=True,
            cwd=str(self.root),
            check=False,
            timeout=600,
        )

        # Print output for debugging
        if result.stdout:
            print("\nBuilder stdout:")
            print(result.stdout)
        if result.stderr:
            print("\nBuilder stderr:")
            print(result.stderr)

        # Check result
        if result.returncode != 0:
            # Check if it's just because the builder tool is unavailable
            if "exec format error" in result.stderr or "not found" in result.stderr:
                pytest.fail("Builder tool not compatible with this system.")

            pytest.fail(f"Add-on builder validation failed with exit code {result.returncode}")

        print("✓ Add-on builder validation passed")

    def test_build_yaml_if_exists(self):
        """If build.yaml exists, validate its structure."""
        build_path = self.root / "build.yaml"

        if not build_path.exists():
            pytest.skip("build.yaml not present (optional)")

        with open(build_path) as f:
            build_cfg = yaml.safe_load(f)

        assert "build_from" in build_cfg, "build.yaml must contain 'build_from'"
        assert isinstance(build_cfg["build_from"], dict), "'build_from' must be a dictionary"

        print("✓ build.yaml structure valid")
        print(f"  Architectures defined: {', '.join(build_cfg['build_from'].keys())}")

    def test_addon_configuration_complete(self):
        """Comprehensive validation of add-on configuration.
        Checks all required fields and common configuration issues.
        """
        cfg_path = self.root / "config.yaml"
        with open(cfg_path) as f:
            cfg = yaml.safe_load(f)

        # Required top-level fields
        required_fields = ["name", "version", "slug", "description", "arch"]
        for field in required_fields:
            assert field in cfg, f"Missing required field: {field}"

        # Validate specific fields
        assert isinstance(cfg["arch"], list), "arch must be a list"
        assert len(cfg["arch"]) > 0, "arch list cannot be empty"

        valid_archs = ["aarch64", "amd64", "armhf", "armv7", "i386"]
        for arch in cfg["arch"]:
            assert arch in valid_archs, f"Invalid architecture: {arch}"

        # Validate version format (should be semantic versioning)
        version = cfg["version"]
        assert isinstance(version, str), "version must be a string"

        # Validate slug (lowercase, no special chars except dash)
        slug = cfg["slug"]
        assert slug.islower() or "-" in slug, "slug should be lowercase"
        assert slug.replace("-", "").replace("_", "").isalnum(), (
            "slug should only contain alphanumeric characters, dash, or underscore"
        )

        # Optional but common fields
        if "startup" in cfg:
            valid_startup = ["initialize", "system", "services", "application", "once"]
            assert cfg["startup"] in valid_startup, f"Invalid startup value: {cfg['startup']}"

        if "boot" in cfg:
            valid_boot = ["auto", "manual"]
            assert cfg["boot"] in valid_boot, f"Invalid boot value: {cfg['boot']}"

        # Validate ingress configuration
        if cfg.get("ingress"):
            assert "ingress_port" in cfg, "ingress_port required when ingress is enabled"

            ingress_port = cfg["ingress_port"]
            assert isinstance(ingress_port, int), "ingress_port must be an integer"
            assert 1 <= ingress_port <= 65535, "ingress_port must be a valid port number"

            # The dashboard port is optional and has no host mapping by default.
            ports = cfg.get("ports", {})
            port_key = f"{ingress_port}/tcp"
            assert port_key in ports, f"Port {ingress_port} must be configurable in 'ports'"
            assert ports[port_key] is None, "Ingress port must be unpublished by default"

        # Validate URL if present
        if "url" in cfg:
            url = cfg["url"]
            assert url.startswith("http://") or url.startswith("https://"), (
                "URL must start with http:// or https://"
            )

        # Validate map directories if present
        if "map" in cfg:
            assert isinstance(cfg["map"], list), "map must be a list"
            valid_mappings = ["config", "ssl", "addons", "backup", "share", "media"]
            for mapping in cfg["map"]:
                # Handle both "config:rw" and "config" formats
                base_mapping = mapping.split(":")[0]
                assert base_mapping in valid_mappings, f"Invalid map directory: {base_mapping}"

        print("✓ Add-on configuration validation passed")
        print(f"  Name: {cfg['name']}")
        print(f"  Version: {cfg['version']}")
        print(f"  Slug: {cfg['slug']}")
        print(f"  Architectures: {', '.join(cfg['arch'])}")
        if "startup" in cfg:
            print(f"  Startup: {cfg['startup']}")
        if cfg.get("ingress"):
            print(f"  Ingress: enabled on port {cfg['ingress_port']}")

    def test_ingress_configuration_consistent(self):
        """If ingress is enabled, ensure port configuration is correct."""
        cfg_path = self.root / "config.yaml"
        with open(cfg_path) as f:
            cfg = yaml.safe_load(f)

        if not cfg.get("ingress"):
            pytest.skip("Ingress not enabled")

        # If ingress is enabled, check configuration
        assert "ingress_port" in cfg, "ingress_port must be specified when ingress is enabled"

        ingress_port = cfg["ingress_port"]

        # A null mapping lets users opt in to host publication while preserving ingress.
        ports = cfg.get("ports", {})
        port_key = f"{ingress_port}/tcp"
        assert port_key in ports, f"Port {ingress_port} must be configurable in 'ports'"
        assert ports[port_key] is None, "Ingress port must be unpublished by default"

        print(f"✓ Ingress configuration valid (port {ingress_port})")


class _NestedNamespace(SimpleNamespace):
    """A configuration stand-in with the nested value access of ``ConfigEOS``."""

    def get_nested_value(self, path: str):
        value = self
        for key in path.split("/"):
            value = getattr(value, key)
        return value

    def set_nested_value(self, path: str, value) -> None:
        *parents, name = path.split("/")
        setattr(self.get_nested_value("/".join(parents)), name, value)

    def add_to_nested_list(self, path: str, items: list) -> bool:
        current = list(self.get_nested_value(path) or [])
        missing = [item for item in items if item not in current]
        if missing:
            self.set_nested_value(path, [*current, *missing])
        return bool(missing)


class _HomeAssistantAdapterHarness:
    """Provide synthetic adapter dependencies without a Home Assistant instance."""

    _update_data = HomeAssistantAdapter._update_data
    _acquire_data = HomeAssistantAdapter._acquire_data
    _dispatch_control = HomeAssistantAdapter._dispatch_control
    _request = HomeAssistantAdapter._request
    _read_energy_meters = HomeAssistantAdapter._read_energy_meters
    _meter_groups = HomeAssistantAdapter._meter_groups
    _register_meter_keys = HomeAssistantAdapter._register_meter_keys
    _convert_entity_state = HomeAssistantAdapter._convert_entity_state
    _read_measurement_value = HomeAssistantAdapter._read_measurement_value
    _warn_wrong_channel_unit = HomeAssistantAdapter._warn_wrong_channel_unit
    _expected_unit = staticmethod(HomeAssistantAdapter._expected_unit)
    _resolve_device_measurement_key = staticmethod(
        HomeAssistantAdapter._resolve_device_measurement_key
    )

    def __init__(self, configured_key: str, registered_keys: set[str]) -> None:
        homeassistant = SimpleNamespace(
            config_entity_ids=None,
            device_measurement_entity_ids={configured_key: "sensor.synthetic_battery_soc"},
            load_emr_entity_ids=None,
            grid_export_emr_entity_ids=None,
            grid_import_emr_entity_ids=None,
            pv_production_emr_entity_ids=None,
        )
        self.config = _NestedNamespace(
            adapter=SimpleNamespace(homeassistant=homeassistant),
            devices=SimpleNamespace(measurement_keys=list(registered_keys)),
            measurement=SimpleNamespace(channels={}),
        )
        self.ems = SimpleNamespace(
            stage=lambda: EnergyManagementStage.DATA_ACQUISITION,
            observation_datetime=object(),
        )
        self.ems_start_datetime = object()
        self.measurement = SimpleNamespace(
            update_value=AsyncMock(), measurement_channel=Mock(side_effect=ValueError)
        )
        self.get_entity_state = lambda _entity_id: "0.75"
        self.get_entity_state_and_unit: Callable[[str], tuple[str, Optional[str]]] = (
            lambda _entity_id: ("0.75", None)
        )
        self._legacy_device_measurement_key_warning_emitted = False
        self._reported_measurement_units: set[tuple[str, str, str, str]] = set()


class TestConvertToExpectedUnit:
    @pytest.mark.parametrize(
        "value, unit, expected_unit, result",
        [
            (85.0, "%", "factor", 0.85),
            (0.85, None, "factor", 0.85),
            (1.5, "kW", "W", 1500.0),
            (2500.0, "Wh", "kWh", 2.5),
            (3.0, "MWh", "kWh", 3000.0),
            (68.0, "°F", "degC", 20.0),
            (293.15, "K", "degC", 20.0),
            (7.0, "", "W", 7.0),
        ],
    )
    def test_converts(self, value, unit, expected_unit, result) -> None:
        assert convert_to_expected_unit(value, unit, expected_unit) == pytest.approx(result)

    def test_rejects_unknown_unit(self) -> None:
        with pytest.raises(ValueError, match="cannot be converted"):
            convert_to_expected_unit(1.0, "A", "W")

    @pytest.mark.parametrize(
        "key, expected",
        [
            ("battery1-soc-factor", "factor"),
            ("battery1-charge-power-w", "W"),
            ("battery1-temperature-degc", "degC"),
            ("battery1-full-charge-completed", None),
        ],
    )
    def test_expected_unit_of_key(self, key, expected) -> None:
        assert HomeAssistantAdapter._expected_unit(key) == expected


class TestHomeAssistantDeviceMeasurementKeys:
    @pytest.fixture(autouse=True)
    def cec_databases(self):
        """This adapter test needs no CEC reference-device data."""
        yield None

    @pytest.mark.asyncio
    async def test_maps_legacy_key_at_observation_time(self) -> None:
        adapter = _HomeAssistantAdapterHarness("battery1_soc_factor", {"battery1-soc-factor"})

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        adapter.measurement.update_value.assert_awaited_once_with(
            adapter.ems.observation_datetime, "battery1-soc-factor", 0.75
        )
        assert adapter.ems.observation_datetime is not adapter.ems_start_datetime

    @pytest.mark.asyncio
    async def test_converts_legacy_key_with_unit_of_registered_key(self) -> None:
        adapter = _HomeAssistantAdapterHarness("battery1_soc_factor", {"battery1-soc-factor"})
        adapter.get_entity_state_and_unit = lambda _entity_id: ("75", "%")

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        adapter.measurement.update_value.assert_awaited_once_with(
            adapter.ems.observation_datetime, "battery1-soc-factor", pytest.approx(0.75)
        )

    @pytest.mark.asyncio
    async def test_warns_only_once_when_mapping_legacy_key(self, monkeypatch) -> None:
        adapter = _HomeAssistantAdapterHarness("battery1_soc_factor", {"battery1-soc-factor"})
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))
        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        mock_logger.warning.assert_called_once_with(
            "Legacy device measurement key '{}' mapped to registered key '{}'.",
            "battery1_soc_factor",
            "battery1-soc-factor",
        )

    def test_preserves_canonical_key(self) -> None:
        assert (
            HomeAssistantAdapter._resolve_device_measurement_key(
                "battery1-soc-factor", {"battery1-soc-factor"}
            )
            == "battery1-soc-factor"
        )

    def test_preserves_unknown_custom_key(self) -> None:
        assert (
            HomeAssistantAdapter._resolve_device_measurement_key(
                "custom_measurement", {"battery1-soc-factor"}
            )
            == "custom_measurement"
        )

    def test_does_not_guess_ambiguous_legacy_key(self) -> None:
        key = "battery_1_soc_factor"
        registered_keys = {"battery-1-soc-factor", "battery_1-soc-factor"}

        assert HomeAssistantAdapter._resolve_device_measurement_key(key, registered_keys) == key


class TestHomeAssistantMeasurementEntities:
    """Measurement readings of entities that report no usable state."""

    @pytest.fixture(autouse=True)
    def cec_databases(self):
        """This adapter test needs no CEC reference-device data."""
        yield None

    GROUPS = [
        "device_measurement_entity_ids",
        "load_emr_entity_ids",
        "grid_export_emr_entity_ids",
        "grid_import_emr_entity_ids",
        "pv_production_emr_entity_ids",
    ]

    def test_documented_soc_template_requires_valid_percentage(self) -> None:
        """The adapter guide must not turn a missing reading into a full battery."""
        root = Path(__file__).resolve().parents[1]
        guide = root / "docs/akkudoktoreos/adapter/adapterhomeassistant.md"
        section = guide.read_text(encoding="utf-8").split("### Example: Battery SoC conversion", 1)[
            1
        ]
        block = section.split("```yaml", 1)[1].split("```", 1)[0]
        sensor = yaml.safe_load(block)["template"][0]["sensor"][0]

        assert sensor["availability"] == (
            "{{ states('sensor.battery1_soc_percent') | is_number and "
            "0 <= (states('sensor.battery1_soc_percent') | float(-1)) <= 100 }}"
        )
        assert sensor["state"] == (
            "{{ (states('sensor.battery1_soc_percent') | float / 100) | round(3) }}"
        )
        assert sensor["state_class"] == "measurement"

    def test_documented_operation_mode_template_accepts_text(self) -> None:
        """Home Assistant rejects a text state of a sensor with a state class or a unit."""
        root = Path(__file__).resolve().parents[1]
        guide = root / "docs/akkudoktoreos/adapter/adapterhomeassistant.md"
        section = guide.read_text(encoding="utf-8").split("##### Example: UI-usable", 1)[1]
        block = section.split("```yaml", 1)[1].split("```", 1)[0]
        sensor = yaml.safe_load(block)["template"][0]["sensor"][0]

        assert sensor["name"] == "Battery1 Operation Mode"
        assert not {"state_class", "unit_of_measurement"} & set(sensor)

    def _adapter(
        self, group: str, state: str, unit: Optional[str] = None
    ) -> _HomeAssistantAdapterHarness:
        adapter = _HomeAssistantAdapterHarness("battery1-soc-factor", {"battery1-soc-factor"})
        homeassistant = adapter.config.adapter.homeassistant
        homeassistant.device_measurement_entity_ids = None
        entity_id = "sensor.synthetic"
        if group == "device_measurement_entity_ids":
            homeassistant.device_measurement_entity_ids = {"battery1-soc-factor": entity_id}
        else:
            setattr(homeassistant, group, [entity_id])
            adapter.config.measurement = SimpleNamespace(
                load_emr_keys=None,
                grid_export_emr_keys=None,
                grid_import_emr_keys=None,
                pv_production_emr_keys=None,
            )
        adapter.get_entity_state = lambda _entity_id: state
        adapter.get_entity_state_and_unit = lambda _entity_id: (state, unit)
        return adapter

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("group", "state"),
        list(zip(GROUPS, ["unavailable", "unknown", "none", "unavailable", "unknown"])),
    )
    async def test_skips_entity_without_state(self, group, state, monkeypatch) -> None:
        adapter = self._adapter(group, state)
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        adapter.measurement.update_value.assert_not_awaited()
        mock_logger.error.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("group", GROUPS)
    async def test_stores_numeric_state(self, group) -> None:
        adapter = self._adapter(group, "12.5")

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        adapter.measurement.update_value.assert_awaited_once()
        assert adapter.measurement.update_value.await_args.args[2] == 12.5
        # Also a meter is stamped with its reading time, not with the start of the slot.
        assert adapter.measurement.update_value.await_args.args[0] is (
            adapter.ems.observation_datetime
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("group", "state", "unit", "stored"),
        [
            ("device_measurement_entity_ids", "85", "%", 0.85),
            ("load_emr_entity_ids", "2500", "Wh", 2.5),
            ("pv_production_emr_entity_ids", "1.5", "MWh", 1500.0),
        ],
    )
    async def test_stores_reading_in_eos_unit(self, group, state, unit, stored) -> None:
        adapter = self._adapter(group, state, unit)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        adapter.measurement.update_value.assert_awaited_once()
        assert adapter.measurement.update_value.await_args.args[2] == pytest.approx(stored)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("group", "unit"), [("device_measurement_entity_ids", "A"), ("load_emr_entity_ids", "W")]
    )
    async def test_reports_unconvertible_unit(self, group, unit, monkeypatch) -> None:
        adapter = self._adapter(group, "12.5", unit)
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        adapter.measurement.update_value.assert_not_awaited()
        mock_logger.error.assert_called_once()
        assert "sensor.synthetic" in mock_logger.error.call_args.args[0]
        assert f"'{unit}'" in mock_logger.error.call_args.args[0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["playing", "on"])
    async def test_reports_non_numeric_state(self, state, monkeypatch) -> None:
        adapter = self._adapter("load_emr_entity_ids", state)
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)

        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

        adapter.measurement.update_value.assert_not_awaited()
        mock_logger.error.assert_called_once()
        assert "sensor.synthetic" in mock_logger.error.call_args.args[0]

    @pytest.mark.parametrize(
        ("state", "expected"), [("0", 0.0), ("12.5", 12.5), (" 3 ", 3.0), ("", None)]
    )
    def test_read_measurement_value(self, state, expected) -> None:
        adapter = self._adapter("load_emr_entity_ids", state)

        value = HomeAssistantAdapter._read_measurement_value(
            cast(HomeAssistantAdapter, adapter), "sensor.synthetic"
        )
        assert value == expected


CHANNELS: dict[str, dict[str, Any]] = {
    "W": {"quantity": "power", "unit": "W", "integration_method": "hold", "max_gap_seconds": 600},
    "kW": {"quantity": "power", "unit": "kW", "integration_method": "hold", "max_gap_seconds": 600},
    "Wh": {"quantity": "cumulative_energy", "unit": "Wh"},
    "kWh": {"quantity": "cumulative_energy", "unit": "kWh"},
    "degC": {"quantity": "temperature", "unit": "degC"},
    "1": {"quantity": "presence", "unit": "1"},
}


class TestDeviceMeasurementUnit:
    """A reading that is not stored in the unit of its measurement channel is reported once."""

    @pytest.fixture(autouse=True)
    def cec_databases(self):
        """This adapter test needs no CEC reference-device data."""
        yield None

    @pytest.fixture
    def warnings(self, monkeypatch) -> Mock:
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)
        return mock_logger.warning

    @pytest.fixture
    def adapter(self, config_eos) -> HomeAssistantAdapter:
        config_eos.merge_settings_from_dict(
            {
                "measurement": {"load_emr_keys": ["load0_emr"]},
                "devices": {
                    "heat_sources": {
                        "pump": {
                            "device_id": "pump",
                            "kind": "heat_pump",
                            "max_electric_power_w": 3000,
                            "electric_power_measurement_key": "hp-power",
                            "heat_pump": {
                                "preset": "aira_12",
                                "delivery_temperature_measurement_key": "hp-flow",
                            },
                        }
                    }
                },
            }
        )
        adapter = HomeAssistantAdapter()
        adapter._reported_measurement_units.clear()  # the adapter is a singleton
        return adapter

    def _read(self, adapter, key, channel_unit, state, unit) -> Optional[float]:
        """Read an entity for a key, with a channel of its own unless ``channel_unit`` is None."""
        channels = {}
        if channel_unit is not None:
            channels[key] = MeasurementChannelSettings(**CHANNELS[channel_unit])
        adapter.config.measurement.channels = channels
        with patch.object(
            HomeAssistantAdapter, "get_entity_state_and_unit", return_value=(state, unit)
        ):
            return adapter._read_measurement_value(
                "sensor.synthetic", adapter._expected_unit(key), key
            )

    @pytest.mark.parametrize(
        "key, channel_unit, unit, choose_channel_unit",
        [
            ("heater-power", "W", "kW", True),
            ("heater-energy", "kWh", "Wh", True),
            # A channel cannot have these units
            ("heater-power", "W", "MW", False),
            ("room", "degC", "°F", False),
            ("presence", "1", "%", False),
            ("hp-power", "W", "kW", True),
            # A meter has to stay in kWh
            ("load0_emr", "kWh", "Wh", False),
        ],
    )
    def test_warns_once_about_the_unit_of_the_entity(
        self, adapter, warnings, key, channel_unit, unit, choose_channel_unit
    ) -> None:
        for _run in range(2):
            assert self._read(adapter, key, channel_unit, "1.2", unit) == 1.2
        warnings.assert_called_once()
        message = warnings.call_args.args[0]
        assert "'sensor.synthetic'" in message
        assert f"'{key}'" in message
        assert f"'{unit}'" in message
        assert ("set the unit of the channel" in message) is choose_channel_unit

    @pytest.mark.parametrize(
        "key, unit, expected", [("hp-power", "kW", "W"), ("hp-flow", "°F", "degC"), ("load0_emr", "Wh", "kWh")]
    )
    def test_warns_for_a_key_without_a_channel_of_its_own(
        self, adapter, warnings, key, unit, expected
    ) -> None:
        """EOS knows the units of heat source sensors and meters from their settings."""
        assert self._read(adapter, key, None, "1.2", unit) == 1.2
        warnings.assert_called_once()
        assert f"Convert the value to '{expected}'" in warnings.call_args.args[0]

    @pytest.mark.parametrize("unit, stored", [("kW", 1200.0), ("W", 1.2), (None, 1.2)])
    def test_warns_when_the_end_of_the_key_is_not_the_channel_unit(
        self, adapter, warnings, unit, stored
    ) -> None:
        for _run in range(2):
            assert self._read(adapter, "heater-power-w", "kW", "1.2", unit) == stored
        warnings.assert_called_once()
        assert "Set the channel to 'W'" in warnings.call_args.args[0]

    @pytest.mark.parametrize(
        "key, channel_unit, unit",
        [
            ("heater-power", "W", "W"),
            ("heater-power", "W", None),
            ("room", "degC", "°C"),
            ("presence", "1", "1"),
            ("hp-power", "kW", "kW"),
            # Converted to the unit of the end of the key
            ("heater-power-w", "W", "kW"),
            ("room-degc", "degC", "°F"),
            ("battery1-soc-factor", "1", "%"),
        ],
    )
    def test_no_warning(self, adapter, warnings, key, channel_unit, unit) -> None:
        assert self._read(adapter, key, channel_unit, "1.2", unit) is not None
        warnings.assert_not_called()

    @pytest.mark.parametrize(
        "key, unit",
        [
            ("battery1-soc-factor", "%"),
            ("hp-power", "W"),
            ("hp-flow", "°C"),
            ("load0_emr", "kWh"),
            # EOS knows no unit for this key
            ("washer.cycles_completed", "kW"),
        ],
    )
    def test_no_warning_without_a_channel_of_its_own(self, adapter, warnings, key, unit) -> None:
        assert self._read(adapter, key, None, "1.2", unit) is not None
        warnings.assert_not_called()

    def test_no_warning_without_a_value(self, adapter, warnings) -> None:
        assert self._read(adapter, "heater-power", "W", "unavailable", "kW") is None
        warnings.assert_not_called()

    def test_warns_for_each_key_and_channel_unit(self, adapter, warnings) -> None:
        """An entity can be mapped to several keys, and the channel can be corrected wrongly."""
        self._read(adapter, "heater-power", "W", "1.2", "kW")
        self._read(adapter, "other-power", "W", "1.2", "kW")
        self._read(adapter, "heater-power", "Wh", "1.2", "kW")
        assert warnings.call_count == 3


class _ConfigEntityHarness:
    """Run the configuration sync of the adapter against a real EOS configuration."""

    _update_data = HomeAssistantAdapter._update_data
    _acquire_data = HomeAssistantAdapter._acquire_data
    _request = HomeAssistantAdapter._request
    _read_energy_meters = HomeAssistantAdapter._read_energy_meters
    _meter_groups = HomeAssistantAdapter._meter_groups
    _register_meter_keys = HomeAssistantAdapter._register_meter_keys
    _convert_entity_state = HomeAssistantAdapter._convert_entity_state

    def __init__(self, config, states: dict[str, str], unit: Optional[str]) -> None:
        self.config = config
        self.ems = SimpleNamespace(
            stage=lambda: EnergyManagementStage.DATA_ACQUISITION,
            observation_datetime=object(),
        )
        self.ems_start_datetime = object()
        self.measurement = SimpleNamespace(update_value=AsyncMock())
        self.get_entity_state_and_unit = lambda entity_id: (states[entity_id], unit)


class TestHomeAssistantConfigEntityIds:
    BATTERY = "devices/batteries/battery1"

    @pytest.fixture(autouse=True)
    def cec_databases(self):
        """This adapter test needs no CEC reference-device data."""
        yield None

    @pytest.fixture
    def config(self, config_eos):
        config_eos.merge_settings_from_dict(
            {
                "devices": {
                    "batteries": {
                        "battery1": {
                            "device_id": "battery1",
                            "profile_adjustment": {"nominal_capacity_wh": 8000},
                            "min_soc_percentage": 10,
                        }
                    },
                    "home_appliances": {
                        "washer": {"device_id": "washer", "load_profile_power_w": [100, 200]}
                    },
                    "heat_sources": {
                        "pump": {
                            "device_id": "pump",
                            "kind": "heat_pump",
                            "max_electric_power_w": 3000,
                            "heat_pump": {"preset": "aira_12"},
                        }
                    },
                },
                "pvforecast": {"planes": [{"inverter_paco": 5000}]},
            }
        )
        return config_eos

    async def _sync(
        self,
        config,
        entity_ids: dict[str, str],
        states: dict[str, str],
        unit: Optional[str] = None,
    ) -> None:
        config.adapter.homeassistant.config_entity_ids = entity_ids
        adapter = _ConfigEntityHarness(config, states, unit)
        await HomeAssistantAdapter._update_data(cast(HomeAssistantAdapter, adapter))

    @pytest.mark.asyncio
    async def test_sets_value_by_device_id(self, config) -> None:
        await self._sync(
            config,
            {
                "devices/batteries/battery1/profile_adjustment/nominal_capacity_wh": "sensor.capacity"
            },
            {"sensor.capacity": "12000"},
        )
        assert config.devices.batteries["battery1"].profile_adjustment.nominal_capacity_wh == 12000

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key, state, unit, stored",
        [
            (f"{BATTERY}/profile_adjustment/nominal_capacity_wh", "2.0104", "kWh", 2010),
            (f"{BATTERY}/profile_adjustment/nominal_capacity_wh", "0.012", "MWh", 12000),
            (f"{BATTERY}/profile_adjustment/max_charge_power_w", "4600.1234", None, 4600.1234),
            (f"{BATTERY}/profile_adjustment/max_charge_power_w", "4.0205", "kW", 4020.5),
            ("devices/home_appliances/washer/load_profile_power_w/1", "1.5", "kW", 1500),
            # A list index may be negative (the last item); its unit is still the list's unit.
            ("devices/home_appliances/washer/load_profile_power_w/-1", "0.0046", "MW", 4600),
            ("pvforecast/planes/0/inverter_paco", "5.9999", "kW", 6000),
            ("pvforecast/planes/0/peakpower", "0.0055", "MWp", 5.5),
        ],
    )
    async def test_converts_unit(self, config, key, state, unit, stored) -> None:
        await self._sync(config, {key: "sensor.value"}, {"sensor.value": state}, unit)
        assert config.get_nested_value(key) == stored

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key, state, unit, stored",
        [
            ("pvforecast/planes/0/peakpower", "5100.3", "W", 5.1003),
            ("pvforecast/planes/0/peakpower", "0.0055", "MW", 5.5),
            ("pvforecast/planes/0/peakpower", "5.5", "kWp", 5.5),
            ("pvforecast/adaptive/nominal_total_peakpower_kw", "9900", "Wp", 9.9),
            ("load/loadakkudoktor/loadakkudoktor_year_energy_kwh", "5.5", "MWh", 5500),
            ("devices/heat_sources/pump/heat_pump/defrost/frost_energy_per_defrost_kwh", "83", "Wh", 0.083),
            ("pvforecast/adaptive/calibration_prior_kwh", "4000", "Wh", 4),
            (f"{BATTERY}/levelized_cost_of_storage_amt_kwh", "5", "Wh", 5),
        ],
    )
    async def test_converts_unit_to_kilo(
        self, config, monkeypatch, key, state, unit, stored
    ) -> None:
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)
        await self._sync(config, {key: "sensor.value"}, {"sensor.value": state}, unit)
        assert config.get_nested_value(key) == stored
        mock_logger.warning.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key, before, state",
        [
            ("prediction/hours", 48, "on"),
            ("general/latitude", 52.5, "off"),
            (f"{BATTERY}/profile_adjustment/nominal_capacity_wh", 8000, "open"),
            (f"{BATTERY}/profile_adjustment/nominal_capacity_wh", None, "home"),
            (f"{BATTERY}/profile_adjustment/max_charge_power_w", 4000.0, "active"),
            ("pvforecast/planes/0/peakpower", None, "idle"),
            ("eosdash/plan/width/costs", 2, "detected"),
            (f"{BATTERY}/charge_start_datetime", None, "on"),
        ],
    )
    async def test_refuses_on_or_off_for_other_setting(
        self, config, monkeypatch, key, before, state
    ) -> None:
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)
        config.set_nested_value(key, before)

        await self._sync(config, {key: "switch.wrong"}, {"switch.wrong": state})

        assert config.get_nested_value(key) == before
        mock_logger.error.assert_called_once()
        message = mock_logger.error.call_args.args[0]
        assert key in message and "switch.wrong" in message and f"'{state}'" in message

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key, before, state, stored",
        [
            (f"{BATTERY}/full_charge_allow_grid", False, "on", True),
            (f"{BATTERY}/full_charge_allow_grid", True, "closed", False),
            ("pvforecast/planes/0/optimalangles", None, "home", True),
            ("pvforecast/planes/0/optimalangles/", None, "off", False),  # as get_nested_value()
            ("eosdash/plan/visible/costs", True, "off", False),
        ],
    )
    async def test_applies_on_or_off(self, config, key, before, state, stored) -> None:
        config.set_nested_value(key, before)
        await self._sync(config, {key: "switch.value"}, {"switch.value": state})
        assert config.get_nested_value(key) is stored

    @pytest.mark.asyncio
    async def test_keeps_value_and_warns_once_about_other_unit(self, config, monkeypatch) -> None:
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)
        monkeypatch.setattr(homeassistant_module, "_reported_units", set())
        power = f"{self.BATTERY}/profile_adjustment/max_charge_power_w"
        paco = "pvforecast/planes/0/inverter_paco"
        peak = "pvforecast/planes/0/peakpower"

        for state in ("4600", "5000"):
            await self._sync(
                config,
                {power: "sensor.power", paco: "sensor.paco", peak: "sensor.peak"},
                {"sensor.power": state, "sensor.paco": state, "sensor.peak": state},
                "VA",
            )
            assert config.get_nested_value(power) == float(state)
            assert config.get_nested_value(paco) == int(state)
            assert config.get_nested_value(peak) == float(state)

        mock_logger.error.assert_not_called()
        messages = [call.args[0] for call in mock_logger.warning.call_args_list]
        assert len(messages) == 3
        assert power in messages[0] and "sensor.power" in messages[0] and "'VA'" in messages[0]
        assert paco in messages[1]
        assert peak in messages[2] and "is in kW" in messages[2]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key, state, stored",
        [
            (f"{BATTERY}/min_soc_percentage", "0", 0),
            (f"{BATTERY}/min_soc_percentage", "1.0", 1),
            ("general/latitude", "0.0", 0),
            ("general/latitude", "1", 1),
        ],
    )
    async def test_applies_zero_and_one(self, config, key, state, stored) -> None:
        """0 is a value, not a missing state, and 0 and 1 are numbers, not on and off."""
        await self._sync(config, {key: "sensor.value"}, {"sensor.value": state})
        assert config.get_nested_value(key) == stored

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["unavailable", "unknown"])
    async def test_keeps_value_of_unavailable_entity(self, config, state) -> None:
        await self._sync(
            config,
            {
                "devices/batteries/battery1/profile_adjustment/nominal_capacity_wh": "sensor.capacity"
            },
            {"sensor.capacity": state},
        )
        assert config.devices.batteries["battery1"].profile_adjustment.nominal_capacity_wh == 8000

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "config_key",
        [
            "devices/batteries/0/profile_adjustment/nominal_capacity_wh",
            "devices/batteries/battery2/profile_adjustment/nominal_capacity_wh",
            "devices/batteries/battery1/no_such_setting",
        ],
    )
    async def test_does_not_add_unknown_setting(self, config, config_key, monkeypatch) -> None:
        """A path that names no existing setting must not add a device."""
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)

        await self._sync(config, {config_key: "sensor.capacity"}, {"sensor.capacity": "12000"})

        assert list(config.devices.batteries) == ["battery1"]
        assert config.devices.batteries["battery1"].profile_adjustment.nominal_capacity_wh == 8000
        mock_logger.error.assert_called_once()
        assert config_key in mock_logger.error.call_args.args[0]

    @pytest.mark.asyncio
    async def test_keeps_value_if_state_is_not_finite(self, config, monkeypatch) -> None:
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)
        key = "devices/batteries/battery1/profile_adjustment/max_charge_power_w"
        config.set_nested_value(key, 4000.0)

        await self._sync(config, {key: "sensor.power"}, {"sensor.power": "inf"})

        assert config.get_nested_value(key) == 4000
        mock_logger.error.assert_called_once()
        message = mock_logger.error.call_args.args[0]
        assert key in message and "sensor.power" in message


class _ApiAccessHarness:
    """Provide the adapter settings needed to address the Home Assistant REST API."""

    _api_base_and_headers = HomeAssistantAdapter._api_base_and_headers
    get_entity_state_and_unit = HomeAssistantAdapter.get_entity_state_and_unit

    def __init__(self, base_url: Optional[str] = None, token: Optional[str] = None) -> None:
        self.config = SimpleNamespace(
            adapter=SimpleNamespace(homeassistant=SimpleNamespace(base_url=base_url, token=token))
        )


def _adapter(base_url: Optional[str] = None, token: Optional[str] = None) -> HomeAssistantAdapter:
    """Return the harness typed as the adapter whose methods are called with it."""
    return cast(HomeAssistantAdapter, _ApiAccessHarness(base_url=base_url, token=token))


class TestHomeAssistantApiAccess:
    """The adapter reaches Home Assistant through the Supervisor or a configured base_url."""

    def test_uses_supervisor_api_in_addon(self, monkeypatch) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "supervisor-token")
        base_url, headers = HomeAssistantAdapter._api_base_and_headers(_adapter())
        assert base_url == "http://supervisor/core/api"
        assert headers["Authorization"] == "Bearer supervisor-token"

    @pytest.mark.parametrize(
        "base_url", ["http://homeassistant.local:8123", "http://homeassistant.local:8123/"]
    )
    def test_uses_base_url_and_token(self, base_url, monkeypatch) -> None:
        monkeypatch.setenv("SUPERVISOR_TOKEN", "supervisor-token")
        adapter = _adapter(base_url=base_url, token="long-lived-token")
        api, headers = HomeAssistantAdapter._api_base_and_headers(adapter)
        assert api == "http://homeassistant.local:8123/api"
        assert headers["Authorization"] == "Bearer long-lived-token"

    @pytest.mark.parametrize(
        ("base_url", "token"),
        [(None, None), ("http://homeassistant.local:8123", None)],
    )
    def test_raises_without_token(self, base_url, token, monkeypatch) -> None:
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        with pytest.raises(RuntimeError, match="adapter.homeassistant.token"):
            HomeAssistantAdapter._api_base_and_headers(_adapter(base_url=base_url, token=token))

    def test_get_entity_state_requests_base_url(self, monkeypatch) -> None:
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        response = Mock(ok=True)
        response.json.return_value = {"state": "on"}
        get = Mock(return_value=response)
        monkeypatch.setattr(homeassistant_module.requests, "get", get)
        adapter = _adapter(base_url="http://ha:8123", token="long-lived-token")
        assert HomeAssistantAdapter.get_entity_state(adapter, "switch.pump") == "on"
        url = get.call_args.args[0]
        assert url == "http://ha:8123/api/states/switch.pump"
        assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer long-lived-token"

    def test_get_entity_state_and_unit_reads_both_from_one_request(self, monkeypatch) -> None:
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        response = Mock(ok=True)
        response.json.return_value = {
            "state": "1.2",
            "attributes": {"unit_of_measurement": "kW"},
        }
        get = Mock(return_value=response)
        monkeypatch.setattr(homeassistant_module.requests, "get", get)
        adapter = _adapter(base_url="http://ha:8123", token="long-lived-token")
        assert HomeAssistantAdapter.get_entity_state_and_unit(adapter, "sensor.p") == ("1.2", "kW")
        get.assert_called_once()

    def test_the_list_of_input_entities_has_no_output_of_eos(self, monkeypatch) -> None:
        response = Mock(ok=True)
        response.json.return_value = [
            {"entity_id": entity_id}
            for entity_id in (
                "sensor.pv",
                "sensor.eos_battery1",
                "sensor.akkudoktor_eos_plan_status",
            )
        ]
        monkeypatch.setattr(homeassistant_module.requests, "get", Mock(return_value=response))
        adapter = _adapter(base_url="http://ha:8123", token="long-lived-token")
        assert HomeAssistantAdapter.get_homeassistant_entity_ids(adapter) == ["sensor.pv"]

    def test_set_entity_state_posts_to_base_url(self, monkeypatch) -> None:
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
        post = Mock(return_value=Mock(status_code=200))
        monkeypatch.setattr(homeassistant_module.requests, "post", post)
        adapter = _adapter(base_url="http://ha:8123", token="long-lived-token")
        HomeAssistantAdapter.set_entity_state(adapter, "sensor.eos_test", "1")
        assert post.call_args.args[0] == "http://ha:8123/api/states/sensor.eos_test"


class TestHomeAssistantAdapterDispatch:
    @pytest.fixture
    def adapter(self, config_eos):
        config_eos.set_nested_value("adapter/provider", ["HomeAssistant"])
        config_eos.adapter.homeassistant.solution_entity_ids = ["sensor.eos_costs_amt"]
        config_eos.adapter.homeassistant.device_instruction_entity_ids = ["sensor.eos_battery1"]
        ad = HomeAssistantAdapter()
        ad._known_solution_keys = set()  # the provider is a singleton
        ems = MagicMock()
        ems.stage.return_value = EnergyManagementStage.CONTROL_DISPATCH
        object.__setattr__(ad, "ems", ems)
        with (
            patch(
                "akkudoktoreos.adapter.homeassistant.active_solution_values",
                return_value={"costs_amt": 0.5, "grid_wh": 1.0},
            ),
            patch(
                "akkudoktoreos.adapter.homeassistant.active_instruction_states",
                return_value={
                    "battery1": ("self_consumption", {"operation_mode_factor": 1.0}),
                    "ev11": ("idle", {"operation_mode_factor": 0.0}),
                },
            ),
            patch.object(
                HomeAssistantAdapter, "_api_base_and_headers", return_value=("http://ha/api", {})
            ),
            patch.object(homeassistant_module.requests, "get", return_value=Mock(status_code=404)),
            patch.object(HomeAssistantAdapter, "set_entity_state") as set_state,
        ):
            yield ad, set_state

    @pytest.mark.asyncio
    @pytest.mark.parametrize("foreign", [True, False])
    async def test_plan_status_does_not_overwrite_an_existing_foreign_entity(
        self, adapter, config_eos, foreign
    ):
        ad, set_state = adapter
        config_eos.adapter.homeassistant.publish_plan_status = True
        response = Mock(status_code=200)
        response.json.return_value = {"state": "existing", "attributes": {"friendly_name": "Other"}}
        if not foreign:
            response.raise_for_status.side_effect = RuntimeError("401 Unauthorized")
        with (
            patch.object(HomeAssistantAdapter, "_api_base_and_headers", return_value=("http://ha/api", {})),
            patch.object(homeassistant_module.requests, "get", return_value=response),
            patch("akkudoktoreos.adapter.homeassistant.plan_status", return_value=("no_plan", {})),
            patch.object(homeassistant_module.logger, "error") as log_error,
        ):
            await ad.update_data()
        reason = "belongs to another entity" if foreign else "401 Unauthorized"
        message, *args = log_error.call_args.args
        assert reason in message.format(*args)
        assert all(
            call_.args[0] not in {"sensor.eos_plan_status", "sensor.akkudoktor_eos_plan_status"}
            for call_ in set_state.call_args_list
        )

    @pytest.mark.asyncio
    async def test_publishes_plan_status_only_when_enabled(self, adapter, config_eos):
        """The status is sent last: a slow status request must not delay the other entities."""
        ad, set_state = adapter
        config_eos.adapter.homeassistant.publish_plan_status = True
        attributes = {"last_dispatch_at": "2026-01-01T10:00:00Z"}

        def active_states(_ems, _now=None):
            # As without the option: read after the solution values, right before they are sent.
            assert [item.args[0] for item in set_state.call_args_list] == ["sensor.eos_costs_amt"]
            return {"battery1": ("idle", {})}

        with (
            patch(
                "akkudoktoreos.adapter.homeassistant.plan_status",
                return_value=("no_plan", attributes),
            ),
            patch(
                "akkudoktoreos.adapter.homeassistant.active_instruction_states", active_states
            ),
        ):
            await ad.update_data()
        assert set_state.call_args_list[1:] == [
            call("sensor.eos_battery1", "idle", {}),
            call("sensor.akkudoktor_eos_plan_status", "no_plan", attributes),
        ]
        assert attributes["eos_plan_status_source"] == "akkudoktoreos"

        set_state.reset_mock()
        config_eos.adapter.homeassistant.publish_plan_status = False
        with patch("akkudoktoreos.adapter.homeassistant.plan_status", return_value=("no_plan", {})):
            await ad.update_data()
        assert [item.args[0] for item in set_state.call_args_list] == [
            "sensor.eos_costs_amt", "sensor.eos_battery1",
        ]

    @pytest.mark.asyncio
    async def test_plan_status_keeps_dispatch_time_across_slow_ownership_check(
        self, adapter, config_eos
    ):
        ad, set_state = adapter
        settings = config_eos.adapter.homeassistant
        settings.publish_plan_status = True
        settings.device_instruction_entity_ids = ["sensor.eos_dish"]
        transition = to_datetime("2027-01-02T10:00:00Z")
        dispatched_at = transition.subtract(seconds=1)
        clock = dispatched_at
        ad.ems.plan.return_value = EnergyManagementPlan(
            id="p",
            generated_at=transition.subtract(minutes=5),
            valid_until=transition.add(minutes=5),
            instructions=[
                DDBCInstruction(
                    id="dish@run", actuator_id="a", execution_time=transition.subtract(minutes=1),
                    operation_mode_id="RUN", operation_mode_factor=1,
                ),
                DDBCInstruction(
                    id="dish@off", actuator_id="a", execution_time=transition,
                    operation_mode_id="OFF", operation_mode_factor=0,
                ),
            ],
        )

        def ownership_check(*args, **kwargs):
            nonlocal clock
            clock = transition.add(seconds=1)
            return Mock(status_code=404)

        with (
            patch.object(homeassistant_module, "active_instruction_states", active_instruction_states),
            patch.object(homeassistant_module, "to_datetime", side_effect=lambda **_: clock),
            patch("akkudoktoreos.core.emplan.to_datetime", side_effect=lambda **_: clock),
            patch.object(homeassistant_module.requests, "get", side_effect=ownership_check),
        ):
            await ad.update_data()

        device, snapshot = set_state.call_args_list[-2:]
        assert device.args[:2] == ("sensor.eos_dish", "run")
        assert to_datetime(snapshot.args[2]["last_dispatch_at"]) == dispatched_at
        instruction = snapshot.args[2]["instructions"]["dish"]
        assert instruction["mode"] == "run"
        assert to_datetime(instruction["valid_until"]) == transition

    @pytest.mark.asyncio
    async def test_status_ownership_check_runs_after_other_adapters(self, adapter, config_eos):
        config_eos.adapter.homeassistant.publish_plan_status = True
        nodered_update = AsyncMock()
        mqtt_update = AsyncMock()
        ownership = Mock(return_value=Mock(status_code=404))

        def ownership_check(*args, **kwargs):
            nodered_update.assert_awaited_once()
            mqtt_update.assert_awaited_once()
            return ownership(*args, **kwargs)

        with (
            patch.object(NodeREDAdapter, "update_data", nodered_update),
            patch.object(MQTTAdapter, "update_data", mqtt_update),
            patch.object(homeassistant_module.requests, "get", side_effect=ownership_check),
            patch.object(homeassistant_module, "plan_status", return_value=("no_plan", {})),
        ):
            await homeassistant_module.get_adapter().update_data()
        ownership.assert_called_once()

    @pytest.mark.asyncio
    async def test_plan_status_has_a_separate_name_from_configured_output(self, adapter, config_eos):
        ad, _ = adapter
        config_eos.adapter.homeassistant.publish_plan_status = True
        config_eos.adapter.homeassistant.solution_entity_ids = ["sensor.eos_plan_status"]
        with patch(
            "akkudoktoreos.adapter.homeassistant.plan_status", return_value=("no_plan", {})
        ) as snapshot:
            await ad.update_data()
        snapshot.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("collision", ["solution", "device"])
    async def test_plan_status_has_a_separate_name_from_mqtt(self, adapter, config_eos, collision):
        ad, _ = adapter
        config_eos.adapter.homeassistant.publish_plan_status = True
        ad.ems.plan.return_value.get_resources.return_value = (
            ["plan_status"] if collision == "device" else []
        )
        with (
            patch.object(
                MQTTAdapter,
                "publishes_to_homeassistant",
                side_effect=lambda key, device=False: key == "plan_status"
                and device == (collision == "device"),
            ),
            patch(
                "akkudoktoreos.adapter.homeassistant.active_solution_values",
                return_value={"plan_status": 1} if collision == "solution" else {},
            ),
            patch(
                "akkudoktoreos.adapter.homeassistant.plan_status", return_value=("active", {})
            ) as snapshot,
        ):
            await ad.update_data()
        snapshot.assert_called_once()

    @pytest.mark.asyncio
    async def test_plan_status_can_update_its_own_entity(self, adapter, config_eos):
        ad, set_state = adapter
        config_eos.adapter.homeassistant.publish_plan_status = True
        response = Mock(status_code=200)
        response.json.return_value = {
            "attributes": {"eos_plan_status_source": "akkudoktoreos"}
        }
        with (
            patch.object(homeassistant_module.requests, "get", return_value=response),
            patch("akkudoktoreos.adapter.homeassistant.plan_status", return_value=("no_plan", {})),
        ):
            await ad.update_data()
        assert any(
            item.args[0] == "sensor.akkudoktor_eos_plan_status"
            for item in set_state.call_args_list
        )

    @pytest.mark.asyncio
    async def test_plan_status_keeps_appliances_filtered_from_dispatch(self, adapter, config_eos):
        ad, set_state = adapter
        config_eos.adapter.homeassistant.publish_plan_status = True
        config_eos.adapter.homeassistant.device_instruction_entity_ids = [
            "sensor.eos_battery1", "sensor.eos_appliance1"
        ]
        now = to_datetime(in_timezone="UTC")
        instructions: list[EnergyManagementInstruction] = [
            FRBCInstruction(
                id="battery1@start", actuator_id="a", execution_time=now.subtract(minutes=1),
                operation_mode_id="IDLE", operation_mode_factor=0,
            ),
            DDBCInstruction(
                id="appliance1@start", actuator_id="a", execution_time=now.subtract(minutes=1),
                operation_mode_id="RUN", operation_mode_factor=1,
            ),
        ]
        ad.ems.plan.return_value = EnergyManagementPlan(
            id="p", generated_at=now.subtract(minutes=1), valid_until=now.add(minutes=5),
            instructions=instructions,
        )
        with patch(
            "akkudoktoreos.adapter.homeassistant.active_instruction_states",
            return_value={"battery1": ("idle", {"operation_mode_factor": 0})},
        ):
            await ad.update_data()
        status = next(
            item for item in set_state.call_args_list
            if item.args[0] == "sensor.akkudoktor_eos_plan_status"
        )
        assert set(status.args[2]["instructions"]) == {"battery1", "appliance1"}
        assert status.args[2]["instructions"]["appliance1"]["mode"] == "run"
        assert not any(item.args[0] == "sensor.eos_appliance1" for item in set_state.call_args_list)

    @pytest.mark.asyncio
    async def test_writes_configured_entities(self, adapter):
        ad, set_state = adapter
        await ad.update_data()
        assert set_state.call_args_list == [
            call("sensor.eos_costs_amt", 0.5),
            call("sensor.eos_battery1", "self_consumption", {"operation_mode_factor": 1.0}),
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "values",
        [
            pytest.param({"costs_amt": None}, id="no-value-in-the-interval"),
            pytest.param({"grid_wh": 1.0}, id="not-in-the-solution"),
        ],
    )
    async def test_a_missing_value_replaces_the_last_one(self, adapter, values):
        """E.g. the PV charge limit no longer applies."""
        ad, set_state = adapter
        with patch(
            "akkudoktoreos.adapter.homeassistant.active_solution_values",
            return_value=values,
        ):
            await ad.update_data()
        assert set_state.call_args_list[0] == call("sensor.eos_costs_amt", "unknown")

    @pytest.mark.asyncio
    async def test_a_name_no_solution_contained_is_warned_about_once(
        self, adapter, config_eos, monkeypatch
    ):
        """A typing error looks like a value that does not apply, a dropped value is no error."""
        ad, set_state = adapter
        config_eos.adapter.homeassistant.solution_entity_ids = [
            "sensor.eos_cost_amt",
            "sensor.eos_costs_amt",
        ]
        mock_logger = Mock()
        monkeypatch.setattr(homeassistant_module, "logger", mock_logger)
        for values in ({"costs_amt": 0.5}, {"grid_wh": 1.0}, {"grid_wh": 1.0}):
            with patch(
                "akkudoktoreos.adapter.homeassistant.active_solution_values",
                return_value=values,
            ):
                await ad.update_data()
        assert set_state.call_args_list.count(call("sensor.eos_cost_amt", "unknown")) == 3
        assert set_state.call_args_list.count(call("sensor.eos_costs_amt", "unknown")) == 2
        mock_logger.warning.assert_called_once()
        assert "sensor.eos_cost_amt" in mock_logger.warning.call_args.args

    @pytest.mark.asyncio
    async def test_no_current_solution_keeps_last_values(self, adapter):
        ad, set_state = adapter
        with patch("akkudoktoreos.adapter.homeassistant.active_solution_values", return_value={}):
            await ad.update_data()
        set_state.assert_called_once_with(
            "sensor.eos_battery1", "self_consumption", {"operation_mode_factor": 1.0}
        )

    @pytest.mark.asyncio
    async def test_mqtt_connected_writes_nothing(self, adapter):
        ad, set_state = adapter
        with patch.object(MQTTAdapter, "publishes_to_homeassistant", return_value=True):
            await ad.update_data()
        set_state.assert_not_called()

    @pytest.mark.asyncio
    async def test_writes_what_mqtt_does_not_publish(self, adapter):
        ad, set_state = adapter
        with patch.object(
            MQTTAdapter,
            "publishes_to_homeassistant",
            side_effect=lambda key, device=False: key == "costs_amt",
        ):
            await ad.update_data()
        assert [c.args[0] for c in set_state.call_args_list] == ["sensor.eos_battery1"]

    @pytest.mark.asyncio
    async def test_mqtt_not_connected_keeps_writing(self, adapter):
        # e.g. broker down or login refused: Home Assistant still gets the values
        ad, set_state = adapter
        ad.config.adapter.provider = ["HomeAssistant", "MQTT"]
        with patch.object(MQTTAdapter, "publishes_to_homeassistant", return_value=False):
            await ad.update_data()
        assert set_state.call_count == 2
