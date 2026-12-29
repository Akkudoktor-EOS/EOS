"""Optional protection against DNS rebinding and framing."""

from typing import Any

import pytest
from starlette.testclient import TestClient

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.server.server import ServerCommonSettings
from akkudoktoreos.server.trustedhosts import is_trusted_host


class TestIsTrustedHost:
    SETTINGS = ServerCommonSettings(
        host="eos-host",
        eos_public_url="https://public.example:8443/eos",
        trusted_hosts=["Eos.lan", "docker_eos:8503"],
    )

    @pytest.mark.parametrize(
        "host",
        [
            "192.0.2.1:8503",
            "[fd00::1]:8503",
            "LOCALHOST:8504",
            "eos-host:8503",  # EOSdash reaches EOS by it
            "public.example",
            "eos.LAN.:1234",
            "docker_eos",
            "ec9bffb2-eos:8503",  # the host name of the add-on
        ],
    )
    def test_known(self, host: str, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("socket.gethostname", lambda: "ec9bffb2-eos")
        assert is_trusted_host(host, self.SETTINGS)

    @pytest.mark.parametrize(
        "host", ["", "evil.example", "eos.lan.evil.example", "192.0.2.1.evil.example", "[eos.lan"]
    )
    def test_unknown(self, host: str) -> None:
        assert not is_trusted_host(host, self.SETTINGS)


class TestServerSettings:
    @pytest.mark.parametrize(
        "host", ["", "http://eos.lan", "eos.lan/path", "*.lan", "eos lan", "eos.lan\n"]
    )
    def test_invalid_trusted_host(self, host: str) -> None:
        with pytest.raises(ValueError, match="Not a host name"):
            ServerCommonSettings(trusted_hosts=[host])

    @pytest.mark.parametrize(
        "origin",
        [
            "ha.lan:8123",
            "http://ha.lan/",
            "http://ha.lan:65536",
            "http://ha.lan:\u0668\u0661\u0662\u0663",  # digits, but a header can not hold them
            "http://*.lan",
            "http://[fd00::1]:8123",
            "http://ha.lan; script-src *",
            "http://ha.lan, default-src",
            "http://ha.lan\n",
        ],
    )
    def test_invalid_frame_ancestor(self, origin: str) -> None:
        with pytest.raises(ValueError, match="Not an origin"):
            ServerCommonSettings(frame_ancestors=[origin])


@pytest.mark.parametrize("server", ["eos", "eosdash"])
def test_opt_in_protection(
    server: str, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both servers refuse unknown hosts and send the frame policy, but only if it is set up.

    The first case takes over a second, because it imports the EOS server.
    """
    monkeypatch.setattr("sys.argv", ["eosdash"])
    from akkudoktoreos.server import eos, eosdash

    monkeypatch.setattr(eosdash, "config_eos", config_eos)
    app: Any = eos.app if server == "eos" else eosdash.app
    client = TestClient(app, base_url="http://rebind.example")
    path = "/v1/health" if server == "eos" else "/eosdash/health"
    # After the rebinding, the page is same-origin and can set these headers
    headers = {"X-Forwarded-Host": "localhost", "X-Ingress-Path": "/ingress"}

    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert "Content-Security-Policy" not in response.headers
    assert client.put(path, headers=headers).status_code in (404, 405)  # no such route

    config_eos.server.trusted_hosts = []
    config_eos.server.frame_ancestors = []
    for method in ("GET", "PUT"):
        response = client.request(method, path, headers=headers)
        assert response.status_code == 403
        assert "server.trusted_hosts" in response.text
        assert response.headers["Content-Security-Policy"] == "frame-ancestors 'self'"

    config_eos.server.trusted_hosts = ["rebind.example"]
    config_eos.server.frame_ancestors = ["http://ha.lan:8123", "https://ha.lan"]
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.headers["Content-Security-Policy"] == (
        "frame-ancestors 'self' http://ha.lan:8123 https://ha.lan"
    )
