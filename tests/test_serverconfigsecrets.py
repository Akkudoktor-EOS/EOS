"""Configuration response redaction and safe write-back through the in-process API."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.server.eos import app
from akkudoktoreos.server.rest.secrets import (
    MASK,
    is_masked,
    mask_value,
    redact,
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
