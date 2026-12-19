"""Announcement of the EOS server via mDNS/DNS-SD (Zeroconf).

EOS registers the service type ``_akkudoktor-eos._tcp.local.`` so that clients such as
Home Assistant find the server on the local network without a configured address. The
announcement is a convenience: any failure is logged as a warning and never stops EOS.

The TXT record carries:

- ``version``: the EOS version.
- ``path``: the base path of the REST API.
- ``eosdash_port``: the port of EOSdash, if EOS starts it (``server.startup_eosdash``).
- ``id``: a random instance id that stays the same across restarts and address changes, so
  that clients recognize an EOS instance they already know. It contains no personal data.

EOS checks the addresses every ``REFRESH_INTERVAL_SEC`` and updates the announcement when they
change, e.g. with a new DHCP lease. Until there is an address to announce, or after a failure,
it tries again every ``RETRY_INTERVAL_SEC``. Settings are read at startup; changes take effect
after a restart.

IPv6 temporary (privacy) and deprecated addresses can not be told apart from other addresses
with the interface data available here and may be announced; they are replaced at the next
refresh after the system drops them.
"""

import asyncio
import ipaddress
import os
import socket
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Union

import psutil
from loguru import logger
from zeroconf import InterfaceChoice, IPVersion
from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf

from akkudoktoreos.core.version import __version__
from akkudoktoreos.server.server import ServerCommonSettings, get_host_ip

if TYPE_CHECKING:
    from psutil._ntuples import snicaddr

SERVICE_TYPE = "_akkudoktor-eos._tcp.local."
"""DNS-SD service type of the EOS REST server."""

API_BASE_PATH = "/v1"
"""Base path of the EOS REST API, announced in the TXT record ``path``."""

INSTANCE_ID_FILENAME = "instance_id"
"""Name of the file in ``general.data_folder_path`` that keeps the instance id."""

STOP_TIMEOUT_SEC = 1.0
"""Longest time the shutdown waits for the goodbye packets, and again for closing the sockets.

Keeps the withdrawal well within the stop grace period of e.g. Docker (10 s), so the state
save that follows it is not at risk.
"""

REFRESH_INTERVAL_SEC = 300.0
"""Interval to check the announced addresses for changes."""

RETRY_INTERVAL_SEC = 30.0
"""Interval to try again while there is no address to announce or the announcement failed."""

INSTANCE_ID_PREFIX_LENGTH = 4
"""Characters of the instance id in the instance name, to tell installations on equally named
hosts apart: zeroconf can not resolve a name conflict of instances that start at once."""

# A DNS label has at most 63 bytes. Keep room for the "-N" zeroconf appends on a conflict.
_MAX_INSTANCE_NAME_BYTES = 63 - len("-99")

VIRTUAL_INTERFACE_PREFIXES = (
    "docker",
    "br-",
    "veth",
    "virbr",
    "bridge",
    "vEthernet",
    "utun",
    "tailscale",
    "wg",
    "podman",
    "cni",
    "flannel",
    "zt",
)
"""Name prefixes of container, VM, VPN and overlay interfaces: their addresses are not the ones
clients on the local network use."""

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


def load_instance_id(data_folder: Path) -> str:
    """Return the persistent instance id of this EOS installation.

    The id is a random UUID, created on the first call and kept in the file
    ``<data_folder>/instance_id``. It does not depend on host name, addresses or hardware.

    Args:
        data_folder: The EOS data folder (``general.data_folder_path``).

    Returns:
        The instance id. If the file can not be read or written, a new random id that is
        only valid for this run; a warning is logged.
    """
    path = data_folder / INSTANCE_ID_FILENAME
    try:
        return str(uuid.UUID(path.read_text(encoding="utf-8").strip()))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        logger.warning(f"Instance id in '{path}' is not usable, creating a new one: {error}")

    instance_id = str(uuid.uuid4())
    temporary_path: Optional[Path] = None
    try:
        data_folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=data_folder, delete=False
        ) as output:
            temporary_path = Path(output.name)
            output.write(instance_id)
            output.flush()
            os.fsync(output.fileno())
        temporary_path.replace(path)
        temporary_path = None
    except OSError as error:
        logger.warning(
            f"Instance id can not be stored in '{path}', it changes with the next start: {error}"
        )
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return instance_id


def _parse_address(value: str) -> Optional[IPAddress]:
    """Parse an IP address, also with an IPv6 zone index (``fe80::1%eth0``)."""
    try:
        return ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return None


def _is_announceable(address: IPAddress) -> bool:
    """Tell whether clients on the network can reach an address."""
    return not (address.is_loopback or address.is_link_local or address.is_unspecified)


def _is_loopback_host(host: str) -> bool:
    """Tell whether a bind address is a loopback address, so no other host can connect."""
    if host.lower() == "localhost":
        return True
    address = _parse_address(host)
    return address is not None and address.is_loopback


def _default_route_address(version: int) -> Optional[IPAddress]:
    """Return the local address of the default route for an IP version, None without one.

    Connecting a UDP socket sends no packet; it only selects the route.
    """
    if version == 4:
        address = _parse_address(get_host_ip())
        return None if address is None or address.is_loopback else address
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as probe:
            probe.connect(("2001:4860:4860::8888", 80))
            return _parse_address(str(probe.getsockname()[0]))
    except OSError:
        return None


def _interfaces() -> dict[str, list["snicaddr"]]:
    """Return the addresses of the network interfaces, empty if they are unavailable."""
    try:
        return psutil.net_if_addrs()
    except (psutil.Error, OSError) as error:
        logger.debug(f"Network interfaces unavailable for mDNS: {error}")
        return {}


def _interface_addresses(version: int) -> list[IPAddress]:
    """Return the reachable addresses of one IP version of the network interfaces.

    The address of the default route comes first, as clients that use only one address
    (e.g. Home Assistant) take the first one. Addresses of container, VM, VPN and overlay
    interfaces (``VIRTUAL_INTERFACE_PREFIXES``, e.g. ``docker0`` with the Docker host network)
    are left out.
    """
    family = socket.AF_INET if version == 4 else socket.AF_INET6
    candidates: list[IPAddress] = []
    default_route_address = _default_route_address(version)
    if default_route_address is not None:
        candidates.append(default_route_address)
    for interface_name, interface in _interfaces().items():
        if interface_name.startswith(VIRTUAL_INTERFACE_PREFIXES):
            continue
        for interface_address in interface:
            if interface_address.family != family:
                continue
            address = _parse_address(interface_address.address)
            if address is not None:
                candidates.append(address)
    return [address for address in dict.fromkeys(candidates) if _is_announceable(address)]


def announced_addresses(host: str, mdns_host: Optional[str]) -> list[str]:
    """Return the addresses to announce for the EOS server.

    Args:
        host: The address the EOS server binds to (``server.host``).
        mdns_host: The address configured to announce instead (``server.mdns_host``).

    Returns:
        ``[mdns_host]`` if it is set. Otherwise the reachable addresses the server listens on:
        the IPv4 interface addresses for ``0.0.0.0``, the IPv6 ones for ``::`` (asyncio binds it
        IPv6 only), or the addresses of ``host``. An empty list if the server only listens on
        a loopback address, as no other host could connect, or if no network is up.
    """
    if mdns_host:
        return [mdns_host]

    bind_address = _parse_address(host)
    if bind_address is not None and bind_address.is_unspecified:
        addresses = _interface_addresses(bind_address.version)
    elif bind_address is not None:
        addresses = [bind_address] if _is_announceable(bind_address) else []
    else:
        try:
            resolved = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        except OSError as error:
            logger.debug(f"EOS host '{host}' can not be resolved for mDNS: {error}")
            return []
        parsed = (_parse_address(str(entry[4][0])) for entry in resolved)
        addresses = [
            address
            for address in dict.fromkeys(parsed)
            if address is not None and _is_announceable(address)
        ]
    return [str(address) for address in addresses]


def listen_interfaces(addresses: list[str]) -> Union[list[str], InterfaceChoice]:
    """Return the interfaces for zeroconf: the ones of the announced addresses.

    Zeroconf then sends and answers only there instead of on all interfaces.

    Args:
        addresses: The announced addresses.

    Returns:
        The addresses, if all of them belong to an interface of this host. Otherwise
        ``InterfaceChoice.All``, e.g. for a ``server.mdns_host`` of a proxy or port mapping.
    """
    local = {
        _parse_address(interface_address.address)
        for interface in _interfaces().values()
        for interface_address in interface
    }
    if all(_parse_address(address) in local for address in addresses):
        return list(addresses)
    return InterfaceChoice.All


def instance_name(hostname: str, instance_id: str) -> str:
    """Return the DNS-SD instance name ``EOS (<hostname>) <id prefix>``.

    The id prefix tells installations on equally named hosts apart, e.g. containers.

    Args:
        hostname: The host name; only its first label is used.
        instance_id: The persistent instance id.

    Returns:
        The instance name, the host name shortened so that the name leaves room for the
        ``-N`` that zeroconf appends on a conflict within one DNS label.
    """
    short_hostname = hostname.split(".", 1)[0] or "unknown"
    suffix = f") {instance_id[:INSTANCE_ID_PREFIX_LENGTH]}"
    limit = _MAX_INSTANCE_NAME_BYTES - len("EOS (") - len(suffix.encode("utf-8"))
    encoded = short_hostname.encode("utf-8")[:limit]
    return f"EOS ({encoded.decode('utf-8', errors='ignore')}{suffix}"


def txt_properties(settings: ServerCommonSettings, instance_id: str) -> dict[str, str]:
    """Return the TXT record of the EOS service.

    Args:
        settings: The server settings.
        instance_id: The persistent instance id.

    Returns:
        The TXT record keys and values. ``eosdash_port`` only if EOS starts EOSdash.
    """
    properties = {"version": __version__, "path": API_BASE_PATH, "id": instance_id}
    if settings.startup_eosdash:
        properties["eosdash_port"] = str(settings.eosdash_port)
    return properties


def build_service_info(
    settings: ServerCommonSettings,
    instance_id: str,
    addresses: list[str],
    hostname: str,
) -> AsyncServiceInfo:
    """Build the DNS-SD service record of the EOS server.

    The SRV target is ``eos-<id prefix>.local.``, not the host name of the machine: the
    operating system's own responder may announce that one with other addresses.

    Args:
        settings: The server settings.
        instance_id: The persistent instance id.
        addresses: The IP addresses to announce.
        hostname: The host name for the instance name.

    Returns:
        The service record.
    """
    return AsyncServiceInfo(
        SERVICE_TYPE,
        f"{instance_name(hostname, instance_id)}.{SERVICE_TYPE}",
        port=settings.port,
        properties=txt_properties(settings, instance_id),
        server=f"eos-{instance_id.split('-', 1)[0]}.local.",
        parsed_addresses=addresses,
    )


def _ip_version(addresses: list[str]) -> IPVersion:
    """Return the IP versions zeroconf needs sockets for to announce the addresses."""
    versions = {ipaddress.ip_address(address).version for address in addresses}
    if versions == {6}:
        return IPVersion.V6Only
    return IPVersion.All if 6 in versions else IPVersion.V4Only


def _detect(
    host: str, mdns_host: Optional[str]
) -> tuple[list[str], Union[list[str], InterfaceChoice]]:
    """Return the addresses to announce and the interfaces for zeroconf (blocking)."""
    addresses = announced_addresses(host, mdns_host)
    return addresses, listen_interfaces(addresses) if addresses else InterfaceChoice.All


class MdnsAnnouncement:
    """mDNS/DNS-SD announcement of the EOS server for the lifetime of the app.

    ``start()`` returns at once and runs the announcement in the background, so the probing
    of the name does not delay the startup. The background task registers the service, then
    keeps its addresses up to date and retries after failures. ``stop()`` withdraws it again.
    Nothing raises: the announcement must never stop EOS.

    Args:
        settings: The server settings.
        data_folder: The EOS data folder that keeps the instance id.
    """

    def __init__(self, settings: ServerCommonSettings, data_folder: Path) -> None:
        self._settings = settings
        self._data_folder = data_folder
        self._zeroconf: Optional[AsyncZeroconf] = None
        self._service_info: Optional[AsyncServiceInfo] = None
        self._interfaces: Union[list[str], InterfaceChoice, None] = None
        self._instance_id: Optional[str] = None
        self._problem: Optional[str] = None
        self._task: Optional[asyncio.Task[None]] = None

    def start(self) -> None:
        """Start the announcement in the background, if it is enabled and useful."""
        if not self._settings.mdns_enabled:
            logger.info("mDNS announcement is disabled (server.mdns_enabled).")
            return
        host = str(self._settings.host)
        if self._settings.mdns_host is None and _is_loopback_host(host):
            logger.info(
                f"No mDNS announcement: EOS listens on the loopback address '{host}' only, "
                "which other hosts can not reach. Set server.mdns_host to announce an address."
            )
            return
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        """Refresh the announcement until the task is cancelled."""
        while True:
            await self._refresh()
            registered = self._service_info is not None and self._problem is None
            await asyncio.sleep(REFRESH_INTERVAL_SEC if registered else RETRY_INTERVAL_SEC)

    def _report(self, message: str) -> None:
        """Log a problem as warning once, repeats of it only for debugging."""
        if message == self._problem:
            logger.debug(message)
        else:
            logger.warning(message)
        self._problem = message

    async def _refresh(self) -> None:
        """Register the service or update its addresses; log a warning instead of raising."""
        try:
            addresses, interfaces = await asyncio.to_thread(
                _detect, str(self._settings.host), self._settings.mdns_host
            )
            if not addresses:
                if self._service_info is None:
                    self._report(
                        "EOS has no network address to announce yet via mDNS, it tries again "
                        f"every {RETRY_INTERVAL_SEC:.0f} s."
                    )
                else:
                    self._report(
                        "EOS has no network address anymore, it keeps the last mDNS "
                        f"announcement and checks again every {RETRY_INTERVAL_SEC:.0f} s."
                    )
                return
            if self._service_info is None:
                await self._register(addresses, interfaces)
            elif set(addresses) != set(self._service_info.parsed_addresses()):
                await self._update(addresses, interfaces)
            self._problem = None
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._report(
                f"EOS could not be announced via mDNS, EOS runs without it and tries again "
                f"every {RETRY_INTERVAL_SEC:.0f} s: {error}"
            )

    async def _register(
        self, addresses: list[str], interfaces: Union[list[str], InterfaceChoice]
    ) -> None:
        """Open the sockets and register the service; close them again on a failure."""
        if self._instance_id is None:
            self._instance_id = await asyncio.to_thread(load_instance_id, self._data_folder)
        info = build_service_info(
            self._settings, self._instance_id, addresses, socket.gethostname()
        )
        # Zeroconf binds to the running event loop, so it is created here and not in a worker
        # thread. Creating it only opens and configures sockets, which does not block.
        self._zeroconf = AsyncZeroconf(interfaces=interfaces, ip_version=_ip_version(addresses))
        self._interfaces = interfaces
        try:
            # The first await probes the name, the second waits for the announcements.
            await (await self._zeroconf.async_register_service(info, allow_name_change=True))
        except BaseException:
            await self._close()
            raise
        self._service_info = info
        logger.info(
            f"EOS announced via mDNS as '{info.name}' on {', '.join(addresses)} "
            f"port {self._settings.port}."
        )

    async def _update(
        self, addresses: list[str], interfaces: Union[list[str], InterfaceChoice]
    ) -> None:
        """Announce changed addresses of the registered service."""
        if self._zeroconf is None or self._service_info is None:
            return
        if interfaces != self._interfaces:
            await self._zeroconf.async_update_interfaces(
                interfaces=interfaces, ip_version=_ip_version(addresses)
            )
            self._interfaces = interfaces
        announced = self._service_info.addresses
        self._service_info.addresses = [ipaddress.ip_address(a).packed for a in addresses]
        try:
            await (await self._zeroconf.async_update_service(self._service_info))
        except BaseException:
            # Keep the announced addresses, so the next refresh tries the update again.
            self._service_info.addresses = announced
            raise
        logger.info(f"mDNS announcement of EOS updated to {', '.join(addresses)}.")

    async def _close(self) -> None:
        """Release the sockets within ``STOP_TIMEOUT_SEC``; log a warning instead of raising."""
        zeroconf, self._zeroconf = self._zeroconf, None
        self._interfaces = None
        if zeroconf is None:
            return
        try:
            async with asyncio.timeout(STOP_TIMEOUT_SEC):
                await zeroconf.async_close()
        except Exception as error:
            logger.warning(f"mDNS sockets of EOS could not be closed cleanly: {error!r}")

    async def stop(self) -> None:
        """Withdraw the announcement and release the sockets; log a warning instead of raising.

        Takes at most ``2 * STOP_TIMEOUT_SEC``.
        """
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        info, self._service_info = self._service_info, None
        try:
            if info is not None and self._zeroconf is not None:
                async with asyncio.timeout(STOP_TIMEOUT_SEC):
                    await (await self._zeroconf.async_unregister_service(info))
                logger.info("mDNS announcement of EOS withdrawn.")
        except Exception as error:
            logger.warning(f"mDNS announcement of EOS could not be withdrawn cleanly: {error!r}")
        finally:
            # Release the sockets also if the goodbye packets failed or took too long.
            await self._close()
