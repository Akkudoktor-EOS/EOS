"""Changes are accepted only from the own address of the server."""

from collections.abc import Iterator
from typing import Any

import pytest
from starlette.datastructures import Headers
from starlette.testclient import TestClient

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.server.requestaddress import is_other_address

CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class TestIsOtherAddress:
    @pytest.mark.parametrize(
        "headers",
        [
            {"Host": "eos:8503"},  # a program
            {"Host": "eos:8503", "Origin": "http://EOS:8503"},
            {"Host": "eos", "Origin": "http://eos:8080"},  # nginx with $host
            {"Host": "[fd00::1]:8504", "Origin": "http://[fd00::1]:8504"},
            {"Host": "eos:80", "Origin": "http://eos"},
            {"Host": "10.0.0.2:8504", "X-Forwarded-Host": "ha:8123", "Origin": "http://ha:8123"},
            {"Host": "10.0.0.2:8504", "Origin": "http://public.example:81"},
            {"Host": "10.0.0.2:8504", "Origin": "https://ha", "Sec-Fetch-Site": "same-origin"},
        ],
    )
    def test_own_page_or_program(self, headers: dict[str, str]) -> None:
        assert not is_other_address("POST", Headers(headers), lambda: "http://public.example:81/eos")

    @pytest.mark.parametrize(
        "headers",
        [
            {"Origin": "http://other.example"},
            {"Origin": "http://eos:8000"},  # another service on the same computer
            {"Origin": "http://eos.other.example:8503"},
            {"Origin": "null"},
            {"Origin": ""},
            {"Origin": "http://eos:port"},
            {"Origin": "http://eos:8503", "Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"},
        ],
    )
    def test_other_address(self, headers: dict[str, str]) -> None:
        assert is_other_address("POST", Headers({"Host": "eos:8503", **headers}))


def changing_requests(routes: Any) -> Iterator[tuple[str, str]]:
    """Method and path of all routes that may change something, also of included routers."""
    for route in routes:
        if (router := getattr(route, "original_router", None)) is not None:
            yield from changing_requests(router.routes)
        for method in CHANGING_METHODS & set(getattr(route, "methods", None) or ()):
            yield method, route.path


@pytest.mark.parametrize("server", ["eos", "eosdash"])
def test_every_endpoint_checks_the_address(
    server: str, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No route is left out, also not one that is added later.

    The first case takes over a second, because it imports the EOS server.
    """
    monkeypatch.setattr("sys.argv", ["eosdash"])
    from akkudoktoreos.server import eos, eosdash

    app: Any = eos.app if server == "eos" else eosdash.app
    requests = set(changing_requests(app.routes))
    known = ("POST", "/v1/config/reset") if server == "eos" else ("POST", "/eosdash/admin")
    assert known in requests
    client = TestClient(app)
    for method, path in requests:
        response = client.request(method, path, headers={"Origin": "http://other.example"})
        assert response.status_code == 403, f"{method} {path}"
        assert f"server.{server}_public_url" in response.text
