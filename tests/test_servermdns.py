"""Tests of the mDNS/DNS-SD announcement of the EOS server.

AsyncZeroconf is replaced by a fake: the tests send no multicast.
"""

import asyncio
import ipaddress
import socket
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from zeroconf import InterfaceChoice, IPVersion
from zeroconf._utils.name import service_type_name

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.core.version import __version__
from akkudoktoreos.server import mdns
from akkudoktoreos.server.mdns import (
    SERVICE_TYPE,
    MdnsAnnouncement,
    announced_addresses,
    build_service_info,
    instance_name,
    listen_interfaces,
    load_instance_id,
    txt_properties,
)
from akkudoktoreos.server.server import ServerCommonSettings

INSTANCE_ID = "3f2b8c1e-5d4a-4e6f-9a7b-1c2d3e4f5a6b"
LAN_ADDRESS = "198.51.100.10"


async def _done() -> None:
    """Awaitable that zeroconf returns for the announcements and goodbyes."""


class FakeAsyncZeroconf:
    """Stand-in for AsyncZeroconf that records the calls."""

    instances: list["FakeAsyncZeroconf"] = []
    register_errors: list[Exception] = []
    update_errors: list[Exception] = []
    init_error: Optional[Exception] = None
    registered_event: Optional[asyncio.Event] = None

    def __init__(self, **kwargs: Any) -> None:
        if FakeAsyncZeroconf.init_error is not None:
            raise FakeAsyncZeroconf.init_error
        self.kwargs = kwargs
        self.registered: list[Any] = []
        self.updated: list[list[str]] = []
        self.interface_updates: list[Any] = []
        self.unregistered: list[Any] = []
        self.closed = False
        FakeAsyncZeroconf.instances.append(self)

    async def async_register_service(self, info: Any, **kwargs: Any) -> Any:
        if FakeAsyncZeroconf.register_errors:
            raise FakeAsyncZeroconf.register_errors.pop(0)
        self.registered.append((info, kwargs))
        if FakeAsyncZeroconf.registered_event is not None:
            FakeAsyncZeroconf.registered_event.set()
        return _done()

    async def async_update_service(self, info: Any) -> Any:
        if FakeAsyncZeroconf.update_errors:
            raise FakeAsyncZeroconf.update_errors.pop(0)
        self.updated.append(info.parsed_addresses())
        return _done()

    async def async_update_interfaces(self, interfaces: Any = None, **kwargs: Any) -> None:
        self.interface_updates.append(interfaces)

    async def async_unregister_service(self, info: Any) -> Any:
        self.unregistered.append(info)
        return _done()

    async def async_close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_zeroconf(monkeypatch: pytest.MonkeyPatch) -> type[FakeAsyncZeroconf]:
    """Replace AsyncZeroconf by the fake and reset its recorded state."""
    FakeAsyncZeroconf.instances = []
    FakeAsyncZeroconf.register_errors = []
    FakeAsyncZeroconf.update_errors = []
    FakeAsyncZeroconf.init_error = None
    FakeAsyncZeroconf.registered_event = None
    monkeypatch.setattr(mdns, "AsyncZeroconf", FakeAsyncZeroconf)
    return FakeAsyncZeroconf


def _interface(family: int, value: str) -> Any:
    """A psutil interface address."""
    return SimpleNamespace(family=family, address=value)


@pytest.fixture
def interfaces(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Fake network interfaces and default route addresses; change the dict to change them."""
    table = {
        "lo": [_interface(socket.AF_INET, "127.0.0.1"), _interface(socket.AF_INET6, "::1")],
        "eth0": [
            _interface(socket.AF_INET, "198.51.100.20"),
            _interface(socket.AF_INET6, "2001:db8::20"),
            _interface(socket.AF_INET6, "fe80::1%eth0"),
        ],
        "eth1": [
            _interface(socket.AF_INET, "203.0.113.7"),
            _interface(socket.AF_INET6, "2001:db8::7"),
        ],
        "docker0": [_interface(socket.AF_INET, "192.0.2.1")],
        "veth1a2b": [_interface(socket.AF_INET6, "2001:db8::99")],
        "bridge100": [_interface(socket.AF_INET, "192.0.2.2")],
        "vEthernet (WSL)": [_interface(socket.AF_INET, "192.0.2.3")],
        "utun3": [_interface(socket.AF_INET6, "2001:db8::3")],
        "tailscale0": [_interface(socket.AF_INET, "192.0.2.4")],
        "wg0": [_interface(socket.AF_INET, "192.0.2.5")],
        "podman1": [_interface(socket.AF_INET, "192.0.2.6")],
        "cni0": [_interface(socket.AF_INET, "192.0.2.7")],
        "flannel.1": [_interface(socket.AF_INET, "192.0.2.8")],
        "ztabcdef": [_interface(socket.AF_INET, "192.0.2.9")],
        "zero": [_interface(socket.AF_INET, "169.254.3.4")],
    }
    monkeypatch.setattr(mdns.psutil, "net_if_addrs", lambda: table)
    default_routes = {4: "203.0.113.7", 6: "2001:db8::7"}
    monkeypatch.setattr(
        mdns,
        "_default_route_address",
        lambda version: ipaddress.ip_address(default_routes[version]),
    )
    return table


class TestLoadInstanceId:
    """The persistent instance id."""

    def test_created_once_and_kept(self, tmp_path: Path) -> None:
        """The id is a random UUID, stored on first use and read back afterwards."""
        first = load_instance_id(tmp_path / "data")
        assert uuid.UUID(first).version == 4
        assert (tmp_path / "data" / "instance_id").read_text(encoding="utf-8") == first
        assert load_instance_id(tmp_path / "data") == first

    def test_invalid_file_is_replaced(self, tmp_path: Path) -> None:
        """A file without a UUID is replaced by a new id."""
        (tmp_path / "instance_id").write_text("not a uuid", encoding="utf-8")
        instance_id = load_instance_id(tmp_path)
        assert uuid.UUID(instance_id)
        assert (tmp_path / "instance_id").read_text(encoding="utf-8") == instance_id

    def test_unusable_folder_gives_an_id_for_this_run(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A data folder that can not be written still gives an id, with a warning."""
        not_a_folder = tmp_path / "not_a_folder"
        not_a_folder.write_text("", encoding="utf-8")
        assert uuid.UUID(load_instance_id(not_a_folder))
        assert "it changes with the next start" in caplog.text
        assert not_a_folder.read_text(encoding="utf-8") == ""


class TestAnnouncedAddresses:
    """The addresses that are announced for a bind address."""

    @pytest.mark.parametrize(
        ("host", "expected"),
        [
            ("127.0.0.1", []),
            ("::1", []),
            ("localhost", []),
            ("198.51.100.20", ["198.51.100.20"]),
            ("0.0.0.0", ["203.0.113.7", "198.51.100.20"]),
            # asyncio binds "::" with IPV6_V6ONLY: IPv4 clients can not connect.
            ("::", ["2001:db8::7", "2001:db8::20"]),
        ],
    )
    def test_from_bind_address(
        self, interfaces: dict[str, list[Any]], host: str, expected: list[str]
    ) -> None:
        """The bind address decides which addresses are announced."""
        assert announced_addresses(host, None) == expected

    @pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
    def test_configured_host_wins(self, interfaces: dict[str, list[Any]], host: str) -> None:
        """server.mdns_host replaces the detected addresses."""
        assert announced_addresses(host, "198.51.100.99") == ["198.51.100.99"]

    def test_unresolvable_host_is_not_announced(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A host name that does not resolve gives no address."""

        def fail(*args: Any, **kwargs: Any) -> None:
            raise socket.gaierror("unknown")

        monkeypatch.setattr(mdns.socket, "getaddrinfo", fail)
        assert announced_addresses("eos.invalid", None) == []


class TestListenInterfaces:
    """The interfaces zeroconf listens and sends on."""

    def test_local_addresses_restrict_the_interfaces(
        self, interfaces: dict[str, list[Any]]
    ) -> None:
        """Only the interfaces of the announced addresses are used."""
        assert listen_interfaces(["203.0.113.7", "2001:db8::20"]) == [
            "203.0.113.7",
            "2001:db8::20",
        ]

    def test_foreign_address_uses_all_interfaces(self, interfaces: dict[str, list[Any]]) -> None:
        """An mdns_host that is no local address can not select an interface."""
        assert listen_interfaces(["198.51.100.99"]) is InterfaceChoice.All


class TestServiceInfo:
    """The DNS-SD record of the EOS service."""

    @pytest.mark.parametrize("startup_eosdash", [True, False])
    def test_txt_properties(self, startup_eosdash: bool) -> None:
        """The TXT record holds version, API path, instance id and the port of a started EOSdash."""
        settings = ServerCommonSettings(eosdash_port=9504, startup_eosdash=startup_eosdash)
        expected = {"version": __version__, "path": "/v1", "id": INSTANCE_ID}
        if startup_eosdash:
            expected["eosdash_port"] = "9504"
        assert txt_properties(settings, INSTANCE_ID) == expected

    def test_record(self) -> None:
        """The service record carries type, name, port, SRV target and addresses."""
        settings = ServerCommonSettings(port=9503, eosdash_port=9504)
        info = build_service_info(settings, INSTANCE_ID, ["198.51.100.20"], "eoshost.example.com")
        assert info.type == SERVICE_TYPE == "_akkudoktor-eos._tcp.local."
        assert info.name == f"EOS (eoshost) 3f2b.{SERVICE_TYPE}"
        assert info.port == 9503
        assert info.server == "eos-3f2b8c1e.local."
        assert info.parsed_addresses() == ["198.51.100.20"]
        assert info.decoded_properties["id"] == INSTANCE_ID


class TestInstanceName:
    """The DNS-SD instance name."""

    def test_id_prefix_tells_instances_on_one_host_apart(self) -> None:
        """Two installations on hosts with the same name get different names."""
        other_id = "a1b2c3d4-0000-4000-8000-000000000000"
        assert instance_name("eoshost", INSTANCE_ID) == "EOS (eoshost) 3f2b"
        assert instance_name("eoshost", other_id) == "EOS (eoshost) a1b2"

    @pytest.mark.parametrize("hostname", ["h" * 57, "h" * 80, "ä" * 40])
    def test_long_hostname_leaves_room_for_a_rename(self, hostname: str) -> None:
        """zeroconf can still append "-N" to a name built from a long host name."""
        name = instance_name(hostname, INSTANCE_ID)
        assert len(name.encode("utf-8")) <= 60
        assert name.startswith("EOS (") and name.endswith(") 3f2b")
        service_type_name(f"{name}-99.{SERVICE_TYPE}", strict=True)

    def test_empty_hostname(self) -> None:
        """An empty host name gives a readable instance name."""
        assert instance_name("", INSTANCE_ID) == "EOS (unknown) 3f2b"


class TestMdnsAnnouncement:
    """Registration, refresh and withdrawal of the announcement."""

    @pytest.mark.asyncio
    async def test_refresh_registers_and_stop_unregisters(
        self, fake_zeroconf: type[FakeAsyncZeroconf], tmp_path: Path
    ) -> None:
        """A refresh registers the service, stop unregisters it and closes the sockets."""
        announcement = MdnsAnnouncement(ServerCommonSettings(mdns_host=LAN_ADDRESS), tmp_path)
        await announcement._refresh()

        (zeroconf,) = fake_zeroconf.instances
        ((info, options),) = zeroconf.registered
        assert options == {"allow_name_change": True}
        assert info.parsed_addresses() == [LAN_ADDRESS]
        assert info.decoded_properties["id"] == load_instance_id(tmp_path)

        await announcement.stop()
        assert zeroconf.unregistered == [info]
        assert zeroconf.closed

    @pytest.mark.asyncio
    async def test_zeroconf_listens_on_the_announced_interfaces(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        interfaces: dict[str, list[Any]],
        tmp_path: Path,
    ) -> None:
        """Zeroconf opens sockets only on the interfaces of the announced addresses."""
        announcement = MdnsAnnouncement(ServerCommonSettings(host="0.0.0.0"), tmp_path)
        await announcement._refresh()
        (zeroconf,) = fake_zeroconf.instances
        assert zeroconf.kwargs["interfaces"] == ["203.0.113.7", "198.51.100.20"]
        assert zeroconf.kwargs["ip_version"] == IPVersion.V4Only
        await announcement.stop()

    @pytest.mark.asyncio
    async def test_address_change_updates_the_record(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        interfaces: dict[str, list[Any]],
        tmp_path: Path,
    ) -> None:
        """A changed address (e.g. a new DHCP lease) is announced without a restart."""
        announcement = MdnsAnnouncement(ServerCommonSettings(host="0.0.0.0"), tmp_path)
        await announcement._refresh()
        interfaces["eth0"] = [_interface(socket.AF_INET, "198.51.100.30")]
        await announcement._refresh()
        await announcement._refresh()  # unchanged: no second update

        (zeroconf,) = fake_zeroconf.instances
        assert len(zeroconf.registered) == 1
        assert zeroconf.updated == [["203.0.113.7", "198.51.100.30"]]
        assert zeroconf.interface_updates == [["203.0.113.7", "198.51.100.30"]]
        await announcement.stop()

    @pytest.mark.asyncio
    async def test_failed_update_is_tried_again(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        interfaces: dict[str, list[Any]],
        tmp_path: Path,
    ) -> None:
        """A failed update keeps the announced addresses, so the next refresh retries it."""
        announcement = MdnsAnnouncement(ServerCommonSettings(host="0.0.0.0"), tmp_path)
        await announcement._refresh()
        interfaces["eth0"] = [_interface(socket.AF_INET, "198.51.100.30")]
        FakeAsyncZeroconf.update_errors = [OSError("network is unreachable")]
        await announcement._refresh()
        assert announcement._problem is not None
        await announcement._refresh()

        (zeroconf,) = fake_zeroconf.instances
        assert zeroconf.updated == [["203.0.113.7", "198.51.100.30"]]
        assert announcement._problem is None
        await announcement.stop()

    @pytest.mark.asyncio
    async def test_lost_network_keeps_the_record_and_retries_sooner(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        interfaces: dict[str, list[Any]],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Without an address after the registration the record stays; EOS checks every 30 s."""
        announcement = MdnsAnnouncement(ServerCommonSettings(host="0.0.0.0"), tmp_path)
        await announcement._refresh()
        assert announcement._problem is None
        monkeypatch.setattr(mdns, "_default_route_address", lambda version: None)
        for name in ("eth0", "eth1"):
            interfaces.pop(name)
        await announcement._refresh()
        assert "no network address anymore" in caplog.text
        assert announcement._problem is not None  # _run() waits RETRY_INTERVAL_SEC now
        (zeroconf,) = fake_zeroconf.instances
        assert zeroconf.updated == [] and zeroconf.unregistered == []
        await announcement.stop()

    @pytest.mark.asyncio
    async def test_reordered_addresses_are_no_change(
        self, fake_zeroconf: type[FakeAsyncZeroconf], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """zeroconf lists IPv4 before IPv6; the same addresses in another order need no update."""
        order = [["2001:db8::20", "198.51.100.20"]]
        monkeypatch.setattr(mdns, "_detect", lambda host, mdns_host: (order[0], ["198.51.100.20"]))
        announcement = MdnsAnnouncement(ServerCommonSettings(host="0.0.0.0"), tmp_path)
        await announcement._refresh()
        await announcement._refresh()
        (zeroconf,) = fake_zeroconf.instances
        assert zeroconf.updated == []
        assert zeroconf.kwargs["ip_version"] == IPVersion.All
        await announcement.stop()

    @pytest.mark.asyncio
    async def test_retries_until_the_network_is_up(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        interfaces: dict[str, list[Any]],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Without an address at startup EOS retries and announces once the network is up."""
        monkeypatch.setattr(mdns, "RETRY_INTERVAL_SEC", 0.0)
        monkeypatch.setattr(mdns, "_default_route_address", lambda version: None)
        lan = {name: interfaces.pop(name) for name in ("eth0", "eth1")}
        registered = asyncio.Event()
        fake_zeroconf.registered_event = registered
        announcement = MdnsAnnouncement(ServerCommonSettings(host="0.0.0.0"), tmp_path)
        announcement.start()
        for _ in range(5):
            await asyncio.sleep(0)
        assert fake_zeroconf.instances == []
        assert "no network address to announce yet" in caplog.text
        assert "other hosts can not reach" not in caplog.text

        interfaces.update(lan)
        await asyncio.wait_for(registered.wait(), 1)
        await announcement.stop()
        (zeroconf,) = fake_zeroconf.instances
        assert zeroconf.registered[0][0].parsed_addresses() == ["198.51.100.20", "203.0.113.7"]

    @pytest.mark.asyncio
    async def test_retries_after_a_failure(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A failing registration is retried; its sockets are closed meanwhile."""
        monkeypatch.setattr(mdns, "RETRY_INTERVAL_SEC", 0.0)
        fake_zeroconf.register_errors = [OSError("no multicast"), OSError("no multicast")]
        registered = asyncio.Event()
        fake_zeroconf.registered_event = registered
        announcement = MdnsAnnouncement(ServerCommonSettings(mdns_host=LAN_ADDRESS), tmp_path)
        announcement.start()
        await asyncio.wait_for(registered.wait(), 1)
        await announcement.stop()
        failed_first, failed_second, working = fake_zeroconf.instances
        assert failed_first.closed and failed_second.closed and working.closed
        levels = [
            record.levelname
            for record in caplog.records
            if "could not be announced" in record.getMessage()
        ]
        # The second failure repeats the same problem: logged for debugging only.
        assert "DEBUG" in levels
        assert "WARNING" not in levels[levels.index("DEBUG") :]

    @pytest.mark.asyncio
    async def test_loopback_only_is_not_announced(
        self, fake_zeroconf: type[FakeAsyncZeroconf], tmp_path: Path
    ) -> None:
        """A server on loopback only starts no announcement."""
        announcement = MdnsAnnouncement(ServerCommonSettings(host="127.0.0.1"), tmp_path)
        announcement.start()
        assert announcement._task is None
        await announcement.stop()
        assert fake_zeroconf.instances == []

    @pytest.mark.asyncio
    async def test_disabled(self, fake_zeroconf: type[FakeAsyncZeroconf], tmp_path: Path) -> None:
        """server.mdns_enabled false starts nothing."""
        announcement = MdnsAnnouncement(
            ServerCommonSettings(mdns_enabled=False, mdns_host=LAN_ADDRESS), tmp_path
        )
        announcement.start()
        assert announcement._task is None
        await announcement.stop()
        assert fake_zeroconf.instances == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stage", ["init", "register"])
    async def test_failure_only_warns(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        stage: str,
    ) -> None:
        """A failing Zeroconf only logs a warning and leaves no sockets open."""
        error = OSError("no multicast")
        if stage == "init":
            fake_zeroconf.init_error = error
        else:
            fake_zeroconf.register_errors = [error]
        announcement = MdnsAnnouncement(ServerCommonSettings(mdns_host=LAN_ADDRESS), tmp_path)
        await announcement._refresh()
        assert "could not be announced via mDNS" in caplog.text
        if stage == "register":
            (zeroconf,) = fake_zeroconf.instances
            assert zeroconf.closed
        await announcement.stop()

    @pytest.mark.asyncio
    async def test_stop_while_registering(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A stop during the probing of the name cancels it and releases the sockets."""
        probing = asyncio.Event()

        async def hang(self: FakeAsyncZeroconf, info: Any, **kwargs: Any) -> Any:
            probing.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(fake_zeroconf, "async_register_service", hang)
        announcement = MdnsAnnouncement(ServerCommonSettings(mdns_host=LAN_ADDRESS), tmp_path)
        announcement.start()
        await asyncio.wait_for(probing.wait(), 1)
        await announcement.stop()
        (zeroconf,) = fake_zeroconf.instances
        assert zeroconf.closed

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("method", "message"),
        [
            ("async_unregister_service", "could not be withdrawn cleanly"),
            ("async_close", "could not be closed cleanly"),
        ],
    )
    async def test_failing_stop_only_warns(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
        method: str,
        message: str,
    ) -> None:
        """A failing goodbye still closes the sockets; neither failure raises."""
        closed: list[bool] = []

        async def fail(self: FakeAsyncZeroconf, *args: Any) -> None:
            raise OSError("socket gone")

        async def close(self: FakeAsyncZeroconf) -> None:
            closed.append(True)

        monkeypatch.setattr(fake_zeroconf, "async_close", close)
        monkeypatch.setattr(fake_zeroconf, method, fail)
        announcement = MdnsAnnouncement(ServerCommonSettings(mdns_host=LAN_ADDRESS), tmp_path)
        await announcement._refresh()
        await announcement.stop()
        assert message in caplog.text
        assert closed == ([] if method == "async_close" else [True])

    @pytest.mark.asyncio
    async def test_slow_goodbye_does_not_hold_up_the_shutdown(
        self,
        fake_zeroconf: type[FakeAsyncZeroconf],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Goodbye packets and closing are bounded by STOP_TIMEOUT_SEC each."""
        monkeypatch.setattr(mdns, "STOP_TIMEOUT_SEC", 0.01)

        async def hang(self: FakeAsyncZeroconf, *args: Any) -> None:
            await asyncio.Event().wait()

        monkeypatch.setattr(fake_zeroconf, "async_unregister_service", hang)
        monkeypatch.setattr(fake_zeroconf, "async_close", hang)
        announcement = MdnsAnnouncement(ServerCommonSettings(mdns_host=LAN_ADDRESS), tmp_path)
        await announcement._refresh()
        await asyncio.wait_for(announcement.stop(), 1)


class TestLifespanAnnouncement:
    """The app lifespan announces EOS and withdraws the announcement."""

    @pytest.mark.parametrize("fails", [False, True])
    def test_server_runs_and_withdraws(
        self,
        config_eos: ConfigEOS,
        fake_zeroconf: type[FakeAsyncZeroconf],
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        fails: bool,
    ) -> None:
        """EOS serves requests also if the announcement fails, and withdraws it on shutdown."""
        from fastapi.testclient import TestClient

        from akkudoktoreos.server.eos import app

        announcements: list[MdnsAnnouncement] = []

        def recording_start(self: MdnsAnnouncement) -> None:
            # No background refresh: the test refreshes once, deterministically.
            announcements.append(self)

        monkeypatch.setattr(MdnsAnnouncement, "start", recording_start)
        config_eos.set_nested_value("server/mdns_host", LAN_ADDRESS)
        if fails:
            fake_zeroconf.init_error = OSError("no multicast")
        with TestClient(app) as client:
            (announcement,) = announcements
            portal = client.portal
            assert portal is not None
            portal.call(announcement._refresh)
            assert client.get("/v1/health").status_code == 200
        if fails:
            assert fake_zeroconf.instances == []
            assert "could not be announced via mDNS" in caplog.text
        else:
            (zeroconf,) = fake_zeroconf.instances
            assert len(zeroconf.registered) == 1
            assert len(zeroconf.unregistered) == 1
            assert zeroconf.closed
