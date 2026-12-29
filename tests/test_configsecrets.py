"""Tests for settings from secret files and add-on options."""

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from loguru import logger

from akkudoktoreos.config import configsecrets
from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.configsecrets import load_addon_options, load_secret_files

TOKEN_ENV = "EOS_ELECPRICE__TIBBER__ACCESS_TOKEN"


@pytest.fixture
def log() -> Iterator[list[str]]:
    """Messages logged during the test."""
    messages: list[str] = []
    handler = logger.add(lambda message: messages.append(str(message)), level="DEBUG")
    yield messages
    logger.remove(handler)


@pytest.fixture(autouse=True)
def environment(tmp_path: Path) -> Iterator[None]:
    """Restore the environment after the test; secrets and options are in tmp_path."""
    # Patched in this module only: in an add-on, the configuration would be in /data.
    addon = patch.multiple(
        configsecrets,
        ADDON_OPTIONS_FILE=tmp_path / "options.json",
        is_home_assistant_addon=lambda: True,
    )
    with patch.dict(os.environ, {"EOS_SECRETS_DIR": str(tmp_path)}), addon:
        os.environ.pop(TOKEN_ENV, None)
        yield


def write_secret_file(directory: Path, value: str) -> None:
    (directory / TOKEN_ENV).write_text(f"{value}\n", encoding="utf-8")


def write_addon_option(directory: Path, value: str) -> None:
    options = {"env": [{"name": TOKEN_ENV, "value": value}]}
    (directory / "options.json").write_text(json.dumps(options), encoding="utf-8")


@pytest.mark.parametrize(
    "write, load",
    [(write_secret_file, load_secret_files), (write_addon_option, load_addon_options)],
)
def test_token_is_used_but_not_saved(
    write: Callable[[Path, str], None],
    load: Callable[[], None],
    tmp_path: Path,
    config_eos: ConfigEOS,
    monkeypatch: pytest.MonkeyPatch,
    log: list[str],
) -> None:
    """The token overrides the environment and the file, which keeps its own value."""
    monkeypatch.setattr(ConfigEOS, "_init_config_eos", {"with_file_settings": True})
    config_eos.merge_settings_from_dict({"elecprice": {"tibber": {"access_token": "of-file"}}})
    config_eos.to_config_file()
    os.environ[TOKEN_ENV.lower()] = "of-image"
    write(tmp_path, "new-token")

    load()
    config_eos.reset_settings()
    config_eos.to_config_file()
    config_eos.log_overridden_file_secrets()

    assert config_eos.elecprice.tibber.access_token == "new-token"
    path = config_eos.general.config_file_path
    assert path is not None
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["elecprice"]["tibber"]["access_token"] == "of-file"
    text = "".join(log)
    assert "still holds a value for the secret 'elecprice/tibber/access_token'" in text
    assert "new-token" not in text and "of-file" not in text


class TestLoadSecretFiles:
    """Tests for `load_secret_files`."""

    def test_unusable_files_are_ignored(self, tmp_path: Path, log: list[str]) -> None:
        (tmp_path / "EOS_DATA_DIR").write_text("/elsewhere", encoding="utf-8")
        (tmp_path / "EOS_A__EMPTY").write_text("\n", encoding="utf-8")
        (tmp_path / "EOS_A__BINARY").write_bytes(b"\xff\x00")
        (tmp_path / "EOS_A__FOLDER").mkdir()
        before = dict(os.environ)

        load_secret_files()

        assert dict(os.environ) == before
        assert sum("EOS_A__" in message for message in log) == 3

    def test_missing_directory_is_reported(self, tmp_path: Path, log: list[str]) -> None:
        os.environ["EOS_SECRETS_DIR"] = str(tmp_path / "missing")

        load_secret_files()

        assert "cannot be read" in "".join(log)


class TestLoadAddonOptions:
    """Tests for `load_addon_options`."""

    @pytest.mark.parametrize(
        "content",
        [
            '{"env": [{"name": "EOS_DATA_DIR", "value": "geheim"}]}',
            '{"env": [{"name": "geheim", "value": ""}]}',
            '{"env": ["geheim"]}',
            '{"env": "geheim',
        ],
    )
    def test_invalid_options_are_reported_without_values(
        self, content: str, tmp_path: Path, log: list[str]
    ) -> None:
        (tmp_path / "options.json").write_text(content, encoding="utf-8")
        before = dict(os.environ)

        load_addon_options()

        assert dict(os.environ) == before
        assert "ERROR" in "".join(log) and "geheim" not in "".join(log)

    def test_only_in_the_addon(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_addon_option(tmp_path, "provided")
        monkeypatch.setattr(configsecrets, "is_home_assistant_addon", lambda: False)

        load_addon_options()

        assert TOKEN_ENV not in os.environ
