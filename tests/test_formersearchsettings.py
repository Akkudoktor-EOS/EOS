"""Former settings of the search and the name of the optimizer have no effect.

They are accepted, refused and ignored alike in all sources, with the rules of 0.4.0rc3.
"""

from copy import deepcopy
from typing import Any

import pytest
from fastapi.testclient import TestClient
from loguru import logger

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.configmigrate import migrate_file_data
from akkudoktoreos.optimization import optimization
from akkudoktoreos.server.eos import app

VALID = [
    ("algorithm", "GENETIC"),
    ("algorithm", "GENETIC0"),
    ("genetic/generations", 10),
    ("genetic/individuals", 10),
    ("genetic/workers", 1),
    ("genetic/seed", 42),
    ("genetic/pin_workers", False),
    ("genetic/fitness_cache_max_entries", 1000),
    ("genetic0/generations", 10),
    ("genetic0/individuals", 10),
    ("genetic0/seed", 42),
]
INVALID = [
    ("algorithm", "FLEET"),
    ("algorithm", 5),
    ("algorithm", None),
    ("genetic/generations", "many"),
    ("genetic/generations", 9),
    ("genetic/workers", 0),
    ("genetic/pin_workers", "some"),
    ("genetic0/individuals", [10]),
]
UNKNOWN = ["genetic/unknown", "genetic0/workers", "genetic0/pin_workers"]
LIMITS = {
    "devices": {
        "grid_connection": {"import_limit_w": 4000},
        "batteries": {"battery1": {"min_soc_percentage": 20}},
    },
    "optimization": {"measurement_max_age_seconds": 120},
}


def nested(path: str, value: Any) -> dict[str, Any]:
    for name in reversed(("optimization/" + path).split("/")):
        value = {name: value}
    return value


def state(config_eos: ConfigEOS) -> tuple[Any, Any]:
    return config_eos.model_dump_json(), deepcopy(ConfigEOS._runtime_settings)


@pytest.fixture
def client(config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(optimization, "_ignored_search_settings", set())
    config_eos.merge_settings_from_dict(deepcopy(LIMITS))
    return TestClient(app)


@pytest.fixture
def warnings() -> Any:
    messages: list[str] = []
    handler = logger.add(messages.append, level="WARNING", format="{message}")
    yield messages
    logger.remove(handler)


class TestRest:
    @pytest.mark.parametrize("path, value", VALID)
    def test_a_path_changes_nothing_and_warns_once(
        self, path: str, value: Any, client: TestClient, config_eos: ConfigEOS, warnings: list[str]
    ) -> None:
        before = state(config_eos)
        for _ in range(2):
            assert client.put(f"/v1/config/optimization/{path}", json=value).status_code == 200
        assert state(config_eos) == before
        assert sum(f"optimization/{path} is ignored" in text for text in warnings) == 1
        response = client.get(f"/v1/config/optimization/{path}")
        if path == "algorithm":
            assert response.status_code == 200
            assert response.json() == "OHMRAKEL42"
        else:
            assert response.status_code == 400

    @pytest.mark.parametrize("path, value", VALID)
    def test_the_whole_configuration_changes_only_the_other_values(
        self, path: str, value: Any, client: TestClient, config_eos: ConfigEOS, warnings: list[str]
    ) -> None:
        before = config_eos.model_dump()
        body = {**nested(path, value), "prediction": {"hours": 36}}
        for _ in range(2):
            assert client.put("/v1/config", json=body).status_code == 200
        after = config_eos.model_dump()
        assert config_eos.prediction.hours == 36
        for section in ("optimization", "devices"):
            assert after[section] == before[section]
        assert sum(f"optimization/{path} is ignored" in text for text in warnings) == 1

    @pytest.mark.parametrize("path, value", INVALID)
    def test_an_invalid_value_is_refused_and_nothing_is_stored(
        self, path: str, value: Any, client: TestClient, config_eos: ConfigEOS, warnings: list[str]
    ) -> None:
        before = state(config_eos)
        assert client.put(f"/v1/config/optimization/{path}", json=value).status_code == 400
        assert state(config_eos) == before
        body = {**nested(path, value), "devices": {"grid_connection": {"import_limit_w": 9000}}}
        assert client.put("/v1/config", json=body).status_code == 422
        assert state(config_eos) == before
        assert not [text for text in warnings if "is ignored" in text]

    @pytest.mark.parametrize("path", UNKNOWN)
    def test_an_unknown_path_is_refused(
        self, path: str, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        before = state(config_eos)
        assert client.put(f"/v1/config/optimization/{path}", json=1).status_code == 400
        assert state(config_eos) == before

    @pytest.mark.parametrize("whole", [True, False])
    def test_genetic0_changes_only_the_planning_values_that_are_sent(
        self, whole: bool, client: TestClient, config_eos: ConfigEOS
    ) -> None:
        """Its SoC age of 24 h is for migrated systems. A name does not loosen a limit."""
        sent = {"algorithm": "GENETIC0", "genetic0": {"penalties": {"ev_soc_miss": 9}}}
        if whole:
            answer = client.put("/v1/config", json={"optimization": sent})
            assert config_eos.optimization.measurement_max_age_seconds == 120
        else:  # The section is replaced, so its values are the defaults
            answer = client.put("/v1/config/optimization", json=sent)
            assert config_eos.optimization.measurement_max_age_seconds == 300
        assert answer.status_code == 200
        assert config_eos.optimization.penalties["ev_soc_miss"] == 9


class TestOtherSources:
    """The configuration file and the environment."""

    @pytest.mark.parametrize("path, value", VALID)
    def test_valid(
        self,
        path: str,
        value: Any,
        client: TestClient,
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
        warnings: list[str],
    ) -> None:
        file = {"general": {"version": "0.4.0rc3"}, **nested(path, value)}
        assert "genetic" not in str(migrate_file_data(file)).lower()
        monkeypatch.setenv("EOS_OPTIMIZATION__" + path.upper().replace("/", "__"), str(value))
        config_eos.merge_settings_from_dict({})
        assert config_eos.devices.grid_connection.import_limit_w == 4000
        assert sum(f"optimization/{path} is ignored" in text for text in warnings) == 1

    @pytest.mark.parametrize("path, value", [case for case in INVALID if case[1] is not None])
    def test_invalid(
        self,
        path: str,
        value: Any,
        client: TestClient,
        config_eos: ConfigEOS,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        file = {"general": {"version": "0.4.0rc3"}, **nested(path, value)}
        with pytest.raises(ValueError):
            migrate_file_data(file)
        before = state(config_eos)
        monkeypatch.setenv("EOS_OPTIMIZATION__" + path.upper().replace("/", "__"), str(value))
        with pytest.raises(ValueError):
            config_eos.merge_settings_from_dict({})
        assert state(config_eos) == before
