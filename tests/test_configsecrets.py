"""Tests for settings from secret files and add-on options."""

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from loguru import logger

from akkudoktoreos.config import configsecrets
from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.configsecrets import load_addon_options, load_secret_files
from akkudoktoreos.server import eos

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
    # No other spelling is left that could compete with it
    assert [name for name in os.environ if name.upper() == TOKEN_ENV] == [TOKEN_ENV]
    path = config_eos.general.config_file_path
    assert path is not None
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["elecprice"]["tibber"]["access_token"] == "of-file"
    text = "".join(log)
    assert "still holds a value for the secret 'elecprice/tibber/access_token'" in text
    assert "new-token" not in text and "of-file" not in text


@pytest.mark.parametrize(
    "path",
    [
        "adapter/mqtt/password",
        "elecprice/tibber/access_token",
        "load/vrm/token",
        "pvforecast/pvnode/api_key",
        "pvforecast/solcast/api_key",
        "pvforecast/vrm/token",
    ],
)
def test_empty_value_removes_the_secret_from_the_file(
    path: str, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch, log: list[str]
) -> None:
    """What the warning tells the user to do works for each secret, also a required one."""
    monkeypatch.setattr(ConfigEOS, "_init_config_eos", {"with_file_settings": True})
    config_eos.set_nested_value(path, "of-file")
    config_eos.to_config_file()
    os.environ["EOS_" + path.replace("/", "__").upper()] = "new-token"

    config_eos.set_nested_value(path, "")
    config_eos.to_config_file()
    config_eos.reset_settings()
    config_eos.log_overridden_file_secrets()

    config_file = config_eos.general.config_file_path
    assert config_file is not None and "of-file" not in config_file.read_text(encoding="utf-8")
    assert config_eos.get_nested_value(path) == "new-token"
    assert "still holds" not in "".join(log)


def test_unknown_setting_is_reported(config_eos: ConfigEOS, log: list[str]) -> None:
    names = [TOKEN_ENV, TOKEN_ENV.replace("TIBBER", "TIBBR"), "EOS_DEVICES__BATTERIES__B1__NAME"]
    names.append("EOS_SERVER__EOSDASH_SESSKEY")

    config_eos.log_unknown_environment(names)

    warnings = [message for message in log if "is not a current setting" in message]
    assert len(warnings) == 1 and "TIBBR" in warnings[0]


class TestLoadSecretFiles:
    """Tests for `load_secret_files`."""

    def test_unusable_files_are_ignored(self, tmp_path: Path, log: list[str]) -> None:
        (tmp_path / "EOS_DATA_DIR").write_text("/elsewhere", encoding="utf-8")
        (tmp_path / "EOS_A__EMPTY").write_text("\n", encoding="utf-8")
        (tmp_path / "EOS_A__BINARY").write_bytes(b"\xff\x00")
        (tmp_path / "EOS_A__NUL").write_bytes(b"a\x00b")
        (tmp_path / "EOS_A__FOLDER").mkdir()

        assert load_secret_files() == []

        assert not [name for name in os.environ if name.startswith("EOS_A__")]
        assert os.environ.get("EOS_DATA_DIR") != "/elsewhere"
        assert sum("EOS_A__" in message for message in log) == 4

    @pytest.mark.parametrize("content", [b"\xef\xbb\xbftoken", b"token \r\n \r\n", b"\ntoken"])
    def test_value_without_byte_order_mark_and_spaces(self, content: bytes, tmp_path: Path) -> None:
        (tmp_path / TOKEN_ENV).write_bytes(content)

        load_secret_files()

        assert os.environ[TOKEN_ENV] == "token"

    @pytest.mark.parametrize(
        "name, content",
        [
            (TOKEN_ENV, "geheim\n# Tibber"),
            ("EOS_ELECPRICE__TIBBER", json.dumps({"access_token": "geheim\n"})),
            ("EOS_A__B", json.dumps([{"c": {"password": "geheim\n# note"}}])),
        ],
    )
    def test_secret_with_several_lines_is_ignored(
        self, name: str, content: str, tmp_path: Path, log: list[str]
    ) -> None:
        """An HTTP header with a line break raises an error that names the value."""
        (tmp_path / name).write_text(content, encoding="utf-8")

        assert load_secret_files() == []

        assert "ERROR" in "".join(log) and "geheim" not in "".join(log)

    def test_setting_with_several_lines_is_used(self, tmp_path: Path) -> None:
        """Only a secret has to be one line, not e.g. the JSON of a group."""
        content = '{\n  "access_token": "token"\n}'
        (tmp_path / "EOS_ELECPRICE__TIBBER").write_text(content, encoding="utf-8")

        assert load_secret_files() == ["EOS_ELECPRICE__TIBBER"]

        assert os.environ["EOS_ELECPRICE__TIBBER"] == content

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="No named pipes")
    def test_named_pipe_is_not_read(self, tmp_path: Path) -> None:
        """Reading it would block the start."""
        os.mkfifo(tmp_path / TOKEN_ENV)

        with patch.object(Path, "read_text", side_effect=AssertionError):
            assert load_secret_files() == []

    def test_unreadable_file_is_reported_at_the_first_start(
        self, tmp_path: Path, log: list[str]
    ) -> None:
        """Another value from the environment is in use then."""
        write_secret_file(tmp_path, "token")
        os.environ[TOKEN_ENV] = "of-image"
        with patch.object(Path, "read_text", side_effect=PermissionError):
            load_secret_files()

        assert "ERROR" in "".join(log)

    @pytest.mark.parametrize("method", ["stat", "read_text"])
    def test_restart_as_another_user_inherits_the_value(
        self, method: str, tmp_path: Path, log: list[str]
    ) -> None:
        """Without the permission for the directory, a file can not even be examined."""
        write_secret_file(tmp_path, "token")
        load_secret_files()
        log.clear()

        with patch.object(Path, method, side_effect=PermissionError):
            assert load_secret_files() == []
            assert load_secret_files() == []  # A second restart

        assert os.environ[TOKEN_ENV] == "token"
        assert "is not read again" in "".join(log) and "ERROR" not in "".join(log)

    def test_missing_directory_is_reported(self, tmp_path: Path, log: list[str]) -> None:
        """Not after a restart: the new process inherits the values."""
        directory = tmp_path / "secrets"
        os.environ["EOS_SECRETS_DIR"] = str(directory)

        load_secret_files()
        assert "cannot be read" in "".join(log)

        directory.mkdir()
        load_secret_files()
        directory.rmdir()
        log.clear()
        load_secret_files()
        assert "ERROR" not in "".join(log)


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

    @pytest.mark.parametrize("value, used", [(" token\n", "token"), ("geheim\n# note", None)])
    def test_value_is_checked_like_a_file(
        self, value: str, used: str | None, tmp_path: Path, log: list[str]
    ) -> None:
        write_addon_option(tmp_path, value)

        load_addon_options()

        assert os.environ.get(TOKEN_ENV) == used
        assert "geheim" not in "".join(log)

    def test_only_in_the_addon(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_addon_option(tmp_path, "provided")
        monkeypatch.setattr(configsecrets, "is_home_assistant_addon", lambda: False)

        load_addon_options()

        assert TOKEN_ENV not in os.environ


def test_run_eos_sets_the_environment_before_the_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The add-on option overrides the secret file. The names are checked afterwards."""
    write_secret_file(tmp_path, "of-file")
    write_addon_option(tmp_path, "of-option")
    seen: list[str | None] = []
    config = Mock()
    config.log_unknown_environment.side_effect = InterruptedError

    def get_config(init: bool) -> Mock:
        seen.append(os.environ.get(TOKEN_ENV))
        return config

    monkeypatch.setattr(eos, "logging_until_configured", lambda: None)
    monkeypatch.setattr(eos, "get_config", get_config)
    monkeypatch.setattr(eos, "setup_eos_config", lambda config_eos, **kwargs: None)
    with pytest.raises(InterruptedError):
        eos.run_eos()

    assert seen == ["of-option"]
    config.log_overridden_file_secrets.assert_called_once_with()
    config.log_unknown_environment.assert_called_once_with([TOKEN_ENV, TOKEN_ENV])
