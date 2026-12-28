"""Configuration response redaction and safe write-back through the in-process API."""

import getpass
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from akkudoktoreos.config import config, configencrypt
from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.server import server
from akkudoktoreos.server.eos import app
from akkudoktoreos.server.rest.secrets import (
    MASK,
    is_masked,
    mask_value,
    redact,
    restore_masked,
    strip_masked,
)

HA_TOKEN = "example-home-assistant-credential"
TIBBER_TOKEN = "example-tibber-credential"
CONFIG = "/v1/config"


class TestSecretMasking:
    @pytest.mark.parametrize(
        ("value", "masked"),
        [
            ("postgresql://eos:fake@db:5432/eos", "postgresql://eos:***@db:5432/eos"),
            ("host=db password='two words' dbname=eos", "host=db password=*** dbname=eos"),
            (
                "postgresql://db/eos?password=fake&sslmode=require",
                "postgresql://db/eos?password=***&sslmode=require",
            ),
            ("postgresql://db:5432/eos", "postgresql://db:5432/eos"),
        ],
    )
    def test_only_dsn_password_is_masked(self, value: str, masked: str) -> None:
        assert mask_value("dsn", value) == masked
        assert is_masked("dsn", masked) == (masked != value)

    def test_nested_values_are_masked_and_round_trip_as_omissions(self) -> None:
        source = {"forecast": {"token": HA_TOKEN, "entity": "x", "sites": [{"api_key": "fake"}]}}
        masked = redact(source)
        assert masked == {"forecast": {"token": MASK, "entity": "x", "sites": [{"api_key": MASK}]}}
        assert strip_masked(masked) == {"forecast": {"entity": "x", "sites": [{}]}}
        assert source["forecast"]["token"] == HA_TOKEN
        assert mask_value("token", None) is None
        assert mask_value("api_key", "") == ""


class TestConfigSecretResponses:
    @pytest.fixture
    def settings(
        self, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> tuple[TestClient, ConfigEOS]:
        monkeypatch.setenv("EOS_ELECPRICE__TIBBER__ACCESS_TOKEN", TIBBER_TOKEN)
        config_eos.reset_settings()
        config_eos.merge_settings_from_dict({"pvforecast": {"homeassistant": {"token": HA_TOKEN}}})
        return TestClient(app), config_eos

    def test_reset_and_revert_report_client_errors(
        self, settings: tuple[TestClient, ConfigEOS], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An invalid value of a configuration source is named, and nothing changes."""
        client, config = settings
        response = client.put(f"{CONFIG}/revert", params={"backup_id": "unknown"})
        assert (response.status_code, response.json()["title"]) == (
            404,
            "Configuration backup not found",
        )

        monkeypatch.setenv("EOS_PREDICTION__HOURS", "abc")
        response = client.post(f"{CONFIG}/reset")
        assert response.status_code == 400
        assert "prediction.hours" in response.json()["detail"]
        assert config.pvforecast.homeassistant.token == HA_TOKEN

    def test_read_and_save_responses(self, settings: tuple[TestClient, ConfigEOS]) -> None:
        http, config = settings
        for response in (
            http.get(CONFIG),
            http.get(f"{CONFIG}/pvforecast"),
            http.get(f"{CONFIG}/elecprice/tibber"),
            http.put(f"{CONFIG}/ems/interval", json=120),
            http.put(f"{CONFIG}/file"),
        ):
            assert response.status_code == 200
            assert HA_TOKEN not in response.text
            assert TIBBER_TOKEN not in response.text
        assert http.get(f"{CONFIG}/pvforecast/homeassistant/token").json() == MASK
        assert http.get(f"{CONFIG}/elecprice/tibber/access_token").json() == MASK
        assert http.get(f"{CONFIG}/ems/interval").json() == 120
        assert config.pvforecast.homeassistant.token == HA_TOKEN
        assert config.elecprice.tibber.access_token == TIBBER_TOKEN
        assert config.general.config_file_path is not None
        saved = config.general.config_file_path.read_text(encoding="utf-8")
        assert HA_TOKEN in saved
        assert TIBBER_TOKEN not in saved

    @pytest.mark.parametrize("path", ["pvforecast/planes/x", "adapter/mqtt/device_ids/x"])
    def test_invalid_list_index_names_only_the_path(
        self, settings: tuple[TestClient, ConfigEOS], path: str
    ) -> None:
        http, config = settings
        config.merge_settings_from_dict(
            {
                "pvforecast": {"solcast": {"api_key": HA_TOKEN}},
                "adapter": {"mqtt": {"password": HA_TOKEN}},
            }
        )
        response = http.put(f"{CONFIG}/{path}", json="value")
        assert response.status_code == 400
        assert "Invalid list index 'x'" in response.text
        assert HA_TOKEN not in response.text

    def test_reset_and_revert_mask_effective_settings(
        self, settings: tuple[TestClient, ConfigEOS]
    ) -> None:
        http, config = settings
        config_path = config.general.config_file_path
        assert isinstance(config_path, Path)
        config_path.with_suffix(".snapshot.json").write_text(
            '{"pvforecast":{"homeassistant":{"token":"example-restore-credential"}}}',
            encoding="utf-8",
        )
        reset = http.post(f"{CONFIG}/reset")
        assert reset.status_code == 200
        assert reset.json()["elecprice"]["tibber"]["access_token"] == MASK

        revert = http.put(f"{CONFIG}/revert", params={"backup_id": "snapshot.json"})
        assert revert.status_code == 200
        assert revert.json()["pvforecast"]["homeassistant"]["token"] == MASK
        assert config.pvforecast.homeassistant.token == "example-restore-credential"

    def test_masked_updates_preserve_values_and_sources(
        self, settings: tuple[TestClient, ConfigEOS]
    ) -> None:
        http, config = settings
        assert http.put(f"{CONFIG}/pvforecast/homeassistant/token", json=MASK).status_code == 200
        patch = http.get(f"{CONFIG}/elecprice/tibber").json()
        assert http.put(f"{CONFIG}/elecprice/tibber", json=patch).status_code == 200
        exported = http.get(CONFIG).json()
        exported["ems"]["interval"] = 90
        response = http.put(CONFIG, json=exported)
        assert response.status_code == 200
        assert config.pvforecast.homeassistant.token == HA_TOKEN
        assert config.elecprice.tibber.access_token == TIBBER_TOKEN
        assert config.ems.interval == 90
        assert TIBBER_TOKEN not in config.to_config_json()

        # Only the exact placeholder is reserved.
        response = http.put(f"{CONFIG}/elecprice/tibber/access_token", json="new***credential")
        assert response.status_code == 200
        assert response.json()["elecprice"]["tibber"]["access_token"] == MASK
        assert config.elecprice.tibber.access_token == "new***credential"

    def test_validation_error_omits_submitted_credentials(
        self, settings: tuple[TestClient, ConfigEOS]
    ) -> None:
        http, config = settings
        rejected = "example-invalid-credential"
        response = http.put(f"{CONFIG}/elecprice/tibber/access_token", json=[rejected])
        assert response.status_code == 400
        assert rejected not in response.text
        assert config.elecprice.tibber.access_token == TIBBER_TOKEN


class TestConfigFile:
    """Download the configuration and restore it from the file."""

    MQTT_PASSWORD = "example-mqtt-credential"
    NOTIFY_URL = "https://user:example@hook.local/api/webhook/example-id?auth=example"

    @pytest.fixture
    def client(self, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch) -> TestClient:
        for name in ("EOS_CONFIG_EXPORT_SECRETS", "HASSIO_TOKEN", "SUPERVISOR_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("EOS_CONFIG_EXPORT_SECRETS", "true")
        monkeypatch.setattr(configencrypt, "_SCRYPT_N", 2**4)  # Fast, only for the tests
        monkeypatch.setenv("EOS_ELECPRICE__TIBBER__ACCESS_TOKEN", TIBBER_TOKEN)
        config_eos.reset_settings()
        config_eos.merge_settings_from_dict(
            {
                "adapter": {"mqtt": {"password": self.MQTT_PASSWORD}},
                "prediction": {"hours": 30},
                "ems": {"notify_url": self.NOTIFY_URL},
            }
        )
        return TestClient(app)

    @pytest.mark.parametrize(
        ("path", "password", "url", "name"),
        [
            ("export", MASK, "https://***", "eos_config_2"),
            ("export/secrets", MQTT_PASSWORD, NOTIFY_URL, "with-passwords"),
        ],
    )
    def test_export(
        self, client: TestClient, path: str, password: str, url: str, name: str
    ) -> None:
        """Only the full backup holds secrets, and neither holds one of the environment."""
        response = client.get(f"{CONFIG}/{path}")
        assert response.status_code == 200
        assert response.json()["adapter"]["mqtt"]["password"] == password
        assert response.json()["ems"]["notify_url"] == url
        assert TIBBER_TOKEN not in response.text
        assert name in response.headers["Content-Disposition"]
        assert response.headers["Cache-Control"] == "no-store"

    @pytest.mark.parametrize(
        ("addon", "switch", "status", "detail"),
        [
            (False, "", 403, "EOS_CONFIG_EXPORT_SECRETS=true"),
            (False, "off", 403, "EOS_CONFIG_EXPORT_SECRETS=true"),
            (False, "True", 200, ""),
            (True, "", 403, "backup of Home Assistant"),
            (True, "true", 200, ""),
        ],
    )
    def test_export_of_secrets_switch(
        self,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
        addon: bool,
        switch: str,
        status: int,
        detail: str,
    ) -> None:
        """The full backup is off by default. The masked export is always there."""
        monkeypatch.setenv("EOS_CONFIG_EXPORT_SECRETS", switch)
        if addon:
            monkeypatch.setenv("SUPERVISOR_TOKEN", "example")
        response = client.get(f"{CONFIG}/export/secrets")
        assert response.status_code == status
        assert (self.MQTT_PASSWORD in response.text) == (status == 200)
        assert detail in response.text
        encrypted = client.post(f"{CONFIG}/export/secrets", json={"password": "example-password"})
        assert encrypted.status_code == status
        assert client.get(f"{CONFIG}/export").status_code == 200

    @pytest.mark.parametrize("path", ["export", "export/secrets"])
    def test_restore_replaces(self, client: TestClient, config_eos: ConfigEOS, path: str) -> None:
        """A later change is gone, the secrets are the former ones and keep their source.

        The backup made before brings the change back.
        """
        content = client.get(f"{CONFIG}/{path}").json()
        config_eos.merge_settings_from_dict(
            {
                "prediction": {"hours": 40, "historic_hours": 100},
                "devices": {"batteries": {"later": {"device_id": "later"}}},
            }
        )
        response = client.put(f"{CONFIG}/restore", json=content)
        assert response.status_code == 200
        assert response.json()["missing_secrets"] == response.json()["unknown_settings"] == []
        assert response.json()["saved"] is True
        assert config_eos.prediction.hours == 30
        assert config_eos.prediction.historic_hours != 100
        assert not config_eos.devices.batteries
        assert config_eos.adapter.mqtt.password == self.MQTT_PASSWORD
        assert config_eos.ems.notify_url == self.NOTIFY_URL
        assert config_eos.elecprice.tibber.access_token == TIBBER_TOKEN
        assert TIBBER_TOKEN not in config_eos.to_config_json()

        (backup_id,) = client.get(f"{CONFIG}/backup").json()
        assert response.json()["backup_id"] == backup_id
        assert client.put(f"{CONFIG}/revert", params={"backup_id": backup_id}).status_code == 200
        assert config_eos.prediction.hours == 40
        assert "later" in (config_eos.devices.batteries or {})
        assert config_eos.adapter.mqtt.password == self.MQTT_PASSWORD

    @pytest.mark.parametrize("path", ["restore", "revert"])
    def test_restore_keeps_values_of_the_environment(
        self,
        client: TestClient,
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
        path: str,
    ) -> None:
        """Also those whose default value a validator changes. The file still overrides them."""
        monkeypatch.setenv("EOS_GENERAL__DATA_OUTPUT_SUBPATH", "own-output")
        monkeypatch.setenv("EOS_CACHE__SUBPATH", "own-cache")
        monkeypatch.setenv("EOS_PVFORECAST__ADAPTIVE__WEATHER_MODELS", '["icon_eu"]')
        config_eos.reset_settings()
        models = config_eos.pvforecast.adaptive.weather_models
        content = {"prediction": {"hours": 31}, "cache": {"subpath": "cache"}}
        if path == "restore":
            response = client.put(f"{CONFIG}/restore", json=content)
        else:
            config_file = config_eos.general.config_file_path
            assert config_file is not None
            config_file.with_suffix(".1").write_text(json.dumps(content), encoding="utf-8")
            response = client.put(f"{CONFIG}/revert", params={"backup_id": "1"})
        assert response.status_code == 200, response.text
        assert config_eos.general.data_output_subpath == Path("own-output")
        assert config_eos.pvforecast.adaptive.weather_models == models
        assert config_eos.cache.subpath == Path("cache")

    def test_restore_on_another_system(self, client: TestClient, config_eos: ConfigEOS) -> None:
        """A masked secret without a current value is named and never set to the mask."""
        masked = client.get(f"{CONFIG}/export").json()
        full = client.get(f"{CONFIG}/export/secrets").json()
        config_eos.reset_settings()

        response = client.put(f"{CONFIG}/restore", json=masked)
        assert response.json()["missing_secrets"] == ["adapter/mqtt/password", "ems/notify_url"]
        assert not config_eos.adapter.mqtt.password
        assert config_eos.ems.notify_url is None

        assert client.put(f"{CONFIG}/restore", json=full).json()["missing_secrets"] == []
        assert config_eos.adapter.mqtt.password == self.MQTT_PASSWORD

    def test_restore_without_the_data_folder_of_another_system(
        self, client: TestClient, config_eos: ConfigEOS, tmp_path: Path
    ) -> None:
        """A data folder that can not be created here does not stop the restore, one that can is kept."""
        content = client.get(f"{CONFIG}/export/secrets").json()
        (tmp_path / "file").touch()  # No directory can be created below a file
        content.setdefault("general", {})["data_folder_path"] = str(tmp_path / "file" / "data")
        encrypted = json.loads(configencrypt.encrypt_config(json.dumps(content), "long enough"))
        for body in (content, {**encrypted, "password": "long enough"}):
            config_eos.merge_settings_from_dict({"prediction": {"hours": 40}})
            response = client.put(f"{CONFIG}/restore", json=body)
            assert response.status_code == 200
            assert response.json()["unusable_settings"] == ["general/data_folder_path"]
            assert response.json()["unknown_settings"] == []
            assert config_eos.prediction.hours == 30
            assert config_eos.general.data_folder_path != tmp_path / "file" / "data"

        content["general"]["data_folder_path"] = str(tmp_path / "data")
        response = client.put(f"{CONFIG}/restore", json=content)
        assert response.json()["unusable_settings"] == []
        assert config_eos.general.data_folder_path == tmp_path / "data"

    def test_restore_without_the_data_folder_of_another_platform(
        self,
        client: TestClient,
        config_eos: ConfigEOS,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A path of Windows is a relative one here, or the other way round: it is not created."""
        monkeypatch.chdir(tmp_path)
        folder = "/eos-of-linux/data" if os.name == "nt" else "C:\\Users\\eos\\data"
        content = {"general": {"data_folder_path": folder}, "prediction": {"hours": 31}}
        response = client.put(f"{CONFIG}/restore", json=content)
        assert response.status_code == 200
        assert response.json()["unusable_settings"] == ["general/data_folder_path"]
        assert config_eos.prediction.hours == 31
        assert config_eos.general.data_folder_path != Path(folder)
        assert not Path(folder).exists()

    def test_restore_without_the_user_of_another_system(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        """A user that does not exist here does not stop the restore, one that does is kept."""
        users = {"eos-of-another-system": ["server/run_as_user"]}
        if os.name != "nt":  # Windows can not switch the user
            users[getpass.getuser()] = []
        for user, unusable in users.items():
            content = {"server": {"run_as_user": user}, "prediction": {"hours": 31}}
            response = client.put(f"{CONFIG}/restore", json=content)
            assert response.status_code == 200, response.text
            assert response.json()["unusable_settings"] == unusable
            assert config_eos.prediction.hours == 31
            assert config_eos.server.run_as_user == (None if unusable else user)

    def test_restore_without_the_import_files_of_another_system(
        self, client: TestClient, config_eos: ConfigEOS, tmp_path: Path
    ) -> None:
        """An import file that is missing here does not stop the restore, one that exists is kept."""
        existing = tmp_path / "prices.json"
        existing.touch()
        content = {
            "elecfee": {"elecfeeimport": {"import_file_path": "/eos-of-another-system/fee.json"}},
            "elecprice": {"elecpriceimport": {"import_file_path": str(existing)}},
            "feedintariff": {"feedintariffimport": {"import_file_path": "C:\\eos\\tariff.json"}},
            # The path of an older version
            "load": {"provider_settings": {"LoadImport": {"import_file_path": "missing.json"}}},
            "pvforecast": {"pvforecastimport": {"import_file_path": "missing.json"}},
            "weather": {
                "weatherimport": {"import_file_path": "missing.json", "import_json": "{}"}
            },
            "prediction": {"hours": 31},
        }
        response = client.put(f"{CONFIG}/restore", json=content)
        assert response.status_code == 200, response.text
        assert response.json()["unusable_settings"] == [
            "elecfee/elecfeeimport/import_file_path",
            "feedintariff/feedintariffimport/import_file_path",
            "load/loadimport/import_file_path",
            "pvforecast/pvforecastimport/import_file_path",
            "weather/weatherimport/import_file_path",
        ]
        assert config_eos.prediction.hours == 31
        assert config_eos.elecprice.elecpriceimport.import_file_path == existing
        assert config_eos.weather.weatherimport.import_file_path is None
        assert config_eos.weather.weatherimport.import_json == "{}"

    def test_restore_in_the_add_on_without_the_ports_of_another_system(
        self, client: TestClient, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The add-on can not change its ports. Elsewhere, they are restored."""
        content = {"server": {"port": 8600, "eosdash_port": 8601}, "prediction": {"hours": 31}}
        response = client.put(f"{CONFIG}/restore", json=content)
        assert response.json()["unusable_settings"] == []
        assert config_eos.server.port == 8600
        invalid = {"server": {"port": 5}, "prediction": {"hours": 32}}
        assert client.put(f"{CONFIG}/restore", json=invalid).status_code == 400

        for module in (config, server):
            monkeypatch.setattr(module, "is_home_assistant_addon", lambda: True)
        response = client.put(f"{CONFIG}/restore", json=content)
        assert response.status_code == 200, response.text
        assert response.json()["unusable_settings"] == ["server/port", "server/eosdash_port"]
        assert config_eos.prediction.hours == 31
        assert (config_eos.server.port, config_eos.server.eosdash_port) == (8503, 8504)

    def test_encrypted_backup(self, client: TestClient, config_eos: ConfigEOS) -> None:
        """Only the password opens the backup. No answer shows it."""
        password = "example-p\u00e4ssword"
        response = client.post(f"{CONFIG}/export/secrets", json={"password": password})
        assert response.status_code == 200
        assert "encrypted" in response.headers["Content-Disposition"]
        assert self.MQTT_PASSWORD not in response.text
        backup = response.json()
        config_eos.reset_settings()

        damaged = {**backup, "data": backup["data"][:-8] + "AAAAAAA="}
        for content, detail in (
            (backup, "password is missing"),
            ({**backup, "password": "wrong-password"}, "password is wrong"),
            ({**damaged, "password": password}, "damaged"),
            ({**backup, "password": password, "salt": None}, "damaged"),
            ({**backup, "password": password, "format": "eos-config-encrypted-9"}, "newer"),
        ):
            response = client.put(f"{CONFIG}/restore", json=content)
            assert response.status_code == 400
            assert detail in response.json()["detail"]
            assert password not in response.text
        assert not config_eos.adapter.mqtt.password

        # The same letter in the other encoding of Unicode
        typed = password.replace("\u00e4", "a\u0308")
        response = client.put(f"{CONFIG}/restore", json={**backup, "password": typed})
        assert response.status_code == 200, response.text
        assert config_eos.adapter.mqtt.password == self.MQTT_PASSWORD

    def test_encrypted_backups_do_not_add_up_memory(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Parallel requests derive one key after the other."""
        from cryptography.hazmat.primitives.kdf import scrypt

        running: list[int] = []
        overlaps: list[int] = []

        class SlowScrypt:
            def __init__(self, **_: object) -> None:
                pass

            def derive(self, _: bytes) -> bytes:
                overlaps.extend(running)
                running.append(1)
                time.sleep(0.01)
                running.pop()
                return bytes(32)

        monkeypatch.setattr(scrypt, "Scrypt", SlowScrypt)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: configencrypt.encrypt_config("{}", "example"), range(4)))
        assert not overlaps

    def test_short_password_is_refused(self, client: TestClient) -> None:
        response = client.post(f"{CONFIG}/export/secrets", json={"password": "short-1"})
        assert response.status_code == 422
        assert "short-1" not in response.text

    def test_restore_of_an_older_version(self, client: TestClient, config_eos: ConfigEOS) -> None:
        """The file needs no version, and a setting that has another name now is one, too."""
        testdata = Path(__file__).parent / "testdata"
        former = json.loads((testdata / "eos_config_minimal_0_1_0.json").read_text("utf-8"))
        assert "version" not in former.get("general", {})
        renamed = {"optimization_solution_entity_ids": ["sensor.eos_solution"]}
        for content in (former, {"adapter": {"homeassistant": renamed}}):
            response = client.put(f"{CONFIG}/restore", json=content)
            assert response.status_code == 200, response.text
        assert config_eos.adapter.homeassistant.solution_entity_ids == ["sensor.eos_solution"]

    def test_restore_of_the_whole_configuration(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        """A file of the former export holds the default and computed values, too."""
        content = client.get(CONFIG).json()
        config_eos.merge_settings_from_dict({"prediction": {"hours": 40}})
        response = client.put(f"{CONFIG}/restore", json=content)
        assert response.status_code == 200
        assert response.json()["unknown_settings"] == []
        assert response.json()["missing_secrets"] == []  # The tokens of VRM are the example values
        assert config_eos.prediction.hours == 30
        assert config_eos.adapter.mqtt.password == self.MQTT_PASSWORD

        content["load"]["vrm"]["site_id"] = 4711  # The system of the file uses VRM
        response = client.put(f"{CONFIG}/restore", json=content)
        assert response.json()["missing_secrets"] == ["load/vrm/token"]

    def test_restore_names_what_it_left_out(self, client: TestClient) -> None:
        """A file of a newer version or with a typo, and one that switches the save off."""
        content = {
            "general": {"version": "99.0.0", "config_save_mode": "MANUAL"},
            "prediction": {"hours": 31, "hourz": 5, "empty": None},
            "future": {"a": {"b": 1}, "c": 2},
            # The migration validates these sections as a whole.
            "optimization": {
                "algorithm": "GENETIC",
                "algorithms": ["GENETIC", "GENETIC0"],  # Was a computed value
                "genetic": {"individuals": 300},
                "horizon_hourz": 24,
                "search": {"typo": 1},
                "penalties": {"ev_soc_miss": 5},
                "ev_available_charge_rates_percent": [0.0, 50.0, 100.0],  # Now of the vehicle
            },
            "pvforecast": {
                "akkudoktor": {"backendz": "local"},
                "planes": [{"peakpower": 5.0, "tilt": 30, "userhorizon": [1.0]}],
            },
        }
        answer = client.put(f"{CONFIG}/restore", json=content).json()
        assert answer["unknown_settings"] == [
            "prediction/hourz",
            "future",
            "optimization/horizon_hourz",
            "optimization/search/typo",
            "pvforecast/akkudoktor/backendz",
            "pvforecast/planes/0/tilt",
        ]
        assert answer["saved"] is False

    @pytest.mark.parametrize(
        ("content", "status", "detail"),
        [
            ({"records": []}, 400, "not an EOS configuration"),
            # A request of `POST /optimize`
            ({"ems": {"pv_prognose_wh": [1]}, "pv_akku": {}}, 400, "not an EOS configuration"),
            ({"prediction": {"hourz": 5}, "devices": {}}, 400, "not an EOS configuration"),
            ({"general": {"version": "0.4.0"}}, 400, "not an EOS configuration"),
            ({}, 400, "not an EOS configuration"),
            (
                {"prediction": {"hours": "abc"}, "adapter": {"mqtt": {"password": MASK}}},
                400,
                "hours",
            ),
            ([], 422, ""),
            ({"adapter": {"mqtt": {"username": "\ud800"}}}, 400, "Unicode"),
            ({"prediction": {"hours": 31}, "\ud800": 1}, 400, "Unicode"),
        ],
    )
    def test_restore_refused(
        self, client: TestClient, config_eos: ConfigEOS, content: object, status: int, detail: str
    ) -> None:
        """Nothing changes, and the answer does not show a secret."""
        before = config_eos.to_config_json()
        # Not json=: the client itself refuses a text that is not valid Unicode.
        response = client.put(
            f"{CONFIG}/restore",
            content=json.dumps(content),
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == status
        assert detail in response.json()["detail"]
        assert self.MQTT_PASSWORD not in response.text
        assert json.loads(config_eos.to_config_json()) == json.loads(before)
        assert client.get(f"{CONFIG}/backup").json() == {}
        assert client.get(CONFIG).status_code == 200

    def test_restore_of_deeply_nested_data(self, client: TestClient, config_eos: ConfigEOS) -> None:
        """Data that is nested deeper than Python can handle is refused, nothing changes."""
        before = config_eos.to_config_json()
        nested = '{"x":' * 2000 + "1" + "}" * 2000
        response = client.put(
            f"{CONFIG}/restore",
            content=f'{{"prediction": {{"hours": 31}}, "x": {nested}}}',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 400
        assert json.loads(config_eos.to_config_json()) == json.loads(before)

    def test_merge_of_the_shared_configuration(
        self, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        """Masked values are no new values, also if the setting accepts only a URL."""
        shared = client.get(f"{CONFIG}/export").json()
        assert client.put(CONFIG, json=shared).status_code == 200
        assert config_eos.ems.notify_url == self.NOTIFY_URL
        assert config_eos.adapter.mqtt.password == self.MQTT_PASSWORD

    @pytest.mark.parametrize(
        ("key", "url", "masked"),
        [
            ("base_url", "http://ha:8123/x", "http://ha:8123/x"),
            ("base_url", "http://user:p@s/s@ha:8123/x", "http://***@ha:8123/x"),
            ("base_url", "http://user:p?w@ha:8123/x", "http://***"),
            ("base_url", "https://ha/x?user=me@a.example&token=fake", "https://***"),
            ("base_url", "user:fake@ha:8123", "***@ha:8123"),
            ("base_url", "https://ha/x?token=fake#y", "https://ha/x?***"),
            ("host", "mqtt://user:fake@broker", "mqtt://***@broker"),
            ("notify_url", "https://ntfy.sh/topic", "https://***"),
        ],
    )
    def test_shared_url(self, key: str, url: str, masked: str) -> None:
        """Only the shared file masks a login in a URL. A restore puts it back."""
        assert redact({key: url}) == {key: url}
        assert redact({key: url}, shared=True) == {key: masked}
        assert restore_masked({key: masked}, {key: url}, []) == ({key: url}, [])
        if masked != url:
            assert restore_masked({key: masked}, {key: "http://other"}, []) == ({}, [key])

    @pytest.mark.parametrize(
        ("key", "current", "restored", "kept"),
        [
            ("base_url", "http://ha:8123", "http://HA:8123/", True),
            ("base_url", "http://user:fake@ha", "http://***@ha", True),
            ("base_url", "http://ha:8123", None, True),
            ("base_url", "http://ha:8123", "http://other:8123", False),
            ("base_url", "http://user:fake@ha", "http://***@other", False),
            ("host", None, "other", False),
        ],
    )
    def test_masked_secret_of_another_address(
        self, key: str, current: str | None, restored: str | None, kept: bool
    ) -> None:
        """The file of another user must not send the current token to their address."""
        settings, missing = restore_masked(
            {key: restored, "token": MASK}, {key: current, "token": "fake"}, []
        )
        assert (settings.get("token") == "fake") == kept
        assert ("token" in missing) == (not kept)

    @pytest.mark.parametrize(
        "content",
        [
            {"adapter": {"mqtt": {"password": MASK}}, "adapter/mqtt/host": "other"},
            {
                "adapter": {"mqtt": {"password": MASK, "host": "broker"}},
                "adapter/mqtt/host": "other",
            },
        ],
    )
    def test_masked_secret_of_another_address_named_by_path(
        self, client: TestClient, config_eos: ConfigEOS, content: dict[str, object]
    ) -> None:
        """The migration takes a path as a key: the address in it counts, too."""
        config_eos.merge_settings_from_dict({"adapter": {"mqtt": {"host": "broker"}}})
        response = client.put(f"{CONFIG}/restore", json=content)
        assert response.status_code == 200, response.text
        assert config_eos.adapter.mqtt.host == "other"
        assert not config_eos.adapter.mqtt.password
        assert response.json()["missing_secrets"] == ["adapter/mqtt/password"]

    def test_masked_dsn_of_another_database(self) -> None:
        """The current password belongs to the current database only."""
        current = {"dsn": "postgresql://eos:fake@db/eos"}
        same, other = "postgresql://eos:***@db/eos", "postgresql://eos:***@other/eos"
        assert restore_masked({"dsn": same}, current, []) == (current, [])
        assert restore_masked({"dsn": other}, current, []) == ({}, ["dsn"])
