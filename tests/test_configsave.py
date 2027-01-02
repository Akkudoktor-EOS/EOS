"""Tests for saving the configuration without a temporary directory and at the stop of EOS."""

import json
import tempfile
from pathlib import Path
from typing import NoReturn
from unittest.mock import AsyncMock, Mock

import pytest

from akkudoktoreos.config.config import ConfigEOS, ConfigSaveMode
from akkudoktoreos.config.configmigrate import write_config_file
from akkudoktoreos.server import eos


def test_write_without_temporary_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A read-only root file system has no temporary directory; the file is still replaced."""

    def no_directory(*args: object, **kwargs: object) -> NoReturn:
        raise FileNotFoundError("No usable temporary directory found")

    config_file = tmp_path / "EOS.config.json"
    config_file.write_text("old", encoding="utf-8")
    monkeypatch.setattr(tempfile, "TemporaryDirectory", no_directory)

    write_config_file(config_file, "new")

    assert config_file.read_text(encoding="utf-8") == "new"
    assert not list(tmp_path.glob("*.tmp"))


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Replace the other parts of the EOS state; returns the save of the measurements."""
    measurement = Mock(save=AsyncMock())
    monkeypatch.setattr(eos, "get_prediction", lambda: Mock(save=AsyncMock()))
    monkeypatch.setattr(eos, "get_measurement", lambda: measurement)
    monkeypatch.setattr(eos, "cache_save", Mock())
    return measurement.save


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [ConfigSaveMode.AUTOMATIC, ConfigSaveMode.MANUAL])
async def test_stop_saves_the_configuration(
    mode: ConfigSaveMode,
    config_eos: ConfigEOS,
    state: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_eos.merge_settings_from_dict({"general": {"config_save_mode": mode, "latitude": 48.1}})
    path = config_eos.general.config_file_path
    assert path is not None
    grid_load = AsyncMock()
    monkeypatch.setattr(eos.GridLoad, "save", grid_load)

    await eos.save_eos_state()

    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    automatic = mode == ConfigSaveMode.AUTOMATIC
    assert (saved.get("general", {}).get("latitude") == 48.1) is automatic
    state.assert_awaited_once()
    grid_load.assert_awaited_once()


@pytest.mark.asyncio
async def test_stop_saves_the_rest_without_the_configuration(
    state: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(eos, "autosave_config", Mock(side_effect=OSError("disk full")))

    await eos.save_eos_state()

    state.assert_awaited_once()
