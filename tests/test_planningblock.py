"""EOS does not plan if its configuration file can not be migrated, and publishes nothing."""

import json
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_ohmrakel42ems import ems_world  # noqa: F401  (registers the fixture)
from test_ohmrakel42ems import (
    SIMPLE_DEVICES,
    configure,
)
from test_optimizeresponse import (  # noqa: F401  (client is a fixture)
    body,
    client,
    published,
)
from test_requestfixtures import (  # noqa: F401  (registers the fixture)
    fake_measurement_fixture,
)

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core import ems as ems_module
from akkudoktoreos.core.version import __version__

RESULTS = ("plan", "optimization/solution", "optimization/solution/OHMRAKEL42")


def answers(client: TestClient) -> dict[str, Any]:  # noqa: F811
    """The stored results as a client reads them."""
    found = {name: client.get(f"/v1/energy-management/{name}") for name in RESULTS}
    assert all(answer.status_code == 200 for answer in found.values())
    return {name: answer.json() for name, answer in found.items()}


@pytest.mark.parametrize(
    "path, status", [("/v1/optimize", 503), ("/v1/energy-management/run", 422)]
)
def test_no_result_is_published_after_a_failed_migration(
    path: str,
    status: int,
    client: TestClient,  # noqa: F811
    ems_world: Any,  # noqa: F811
    config_eos: ConfigEOS,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Also if a client has set valid devices again, so a plan would be possible."""
    monkeypatch.setattr(ConfigEOS, "_init_config_eos", {"with_file_settings": True})
    monkeypatch.setattr(ConfigEOS, "_planning_block", None)
    monkeypatch.setattr(ConfigEOS, "_config_file_load_error", None)
    config_file = config_eos.general.config_file_path
    assert config_file is not None

    assert client.post(path, json=body()).status_code == 200
    before, stored = published(ems_world), answers(client)
    calls = ems_world.adapter.update_data.await_count
    notify = ems_module.notify_optimization_completed
    assert isinstance(notify, Mock)
    notified = notify.call_count

    # 0 can not be migrated, see `formersettings`.
    inverter = {"device_id": "inverter1", "max_grid_import_power_w": 0}
    content = json.dumps({"devices": {"inverters": {"inverter1": inverter}}})
    config_file.write_text(content, encoding="utf-8")
    monkeypatch.delattr(config_eos, "_initialized")
    config_eos._setup()  # Like a start of EOS: a reset is refused and keeps the settings
    configure(config_eos, SIMPLE_DEVICES)
    assert config_eos.devices.batteries

    answer = client.post(path, json=body())
    assert answer.status_code == status
    assert "could not be migrated" in answer.json()["detail"]
    assert all(now is then for now, then in zip(published(ems_world), before))
    assert answers(client) == stored  # with its generated_at: not a new result
    assert ems_world.adapter.update_data.await_count == calls + 1  # only the acquisition
    assert notify.call_count == notified
    assert config_file.read_text(encoding="utf-8") == content

    content = json.dumps({"general": {"version": __version__}})
    config_file.write_text(content, encoding="utf-8")
    config_eos.reset_settings()
    configure(config_eos, SIMPLE_DEVICES)
    assert client.post(path, json=body()).status_code == 200
    for name, result in answers(client).items():
        assert result["id"] != stored[name]["id"], name
