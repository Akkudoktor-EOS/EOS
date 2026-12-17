"""EOS announced via mDNS (``_akkudoktor-eos._tcp.local.``, Akkudoktor-EOS/EOS#1737).

Before the setup, Home Assistant offers a discovered EOS as a card (``ConfigFlow.async_step_zeroconf``).
The integration allows one entry (``single_config_entry`` in the manifest): once it exists, Home
Assistant hides "Add hub" and aborts every discovery flow before it starts
(``homeassistant/config_entries.py``, ``ConfigEntriesFlowManager.async_init``). A new IP address of the
EOS of the entry is therefore followed by the running integration: it browses for the service and
updates the entry when EOS answers at the new address; the update listener reloads it.
"""
import ipaddress
import logging
import re
from urllib.parse import urlsplit

from homeassistant.core import callback

from ..const import DOMAIN
from ..energy.sdk.http import request
from .configuration import global_options

_LOGGER = logging.getLogger(__name__)

SERVICE_TYPE = '_akkudoktor-eos._tcp.local.'
PROBE_TIMEOUT_S = 3
# Time to wait for the address and TXT record of an announced service.
RESOLVE_TIMEOUT_MS = 3000
# What any host on the network announces is shown in the frontend, which renders Markdown.
INSTANCE_ID = re.compile(r'[A-Za-z0-9-]{1,64}')


def eos_health(url, timeout=PROBE_TIMEOUT_S):
    """'ok' for an EOS at ``url``, 'not_eos' for another server, None when nothing answers (executor)."""
    try:
        answer = request(url.rstrip('/') + '/v1/health', timeout=timeout)
    except (OSError, ValueError, TypeError):
        return None
    return 'ok' if isinstance(answer, dict) and answer.get('status') == 'alive' else 'not_eos'


def instance_id(discovery_info):
    """The id EOS announces in its TXT record, or None if it is missing or no plain id."""
    value = str(discovery_info.properties.get('id') or '').strip()
    return value if INSTANCE_ID.fullmatch(value) else None


def discovered_url(discovery_info):
    """Address of an EOS announced via mDNS: IPv4 first, IPv6 in brackets; None without a usable address."""
    usable = [address for address in discovery_info.ip_addresses
              if not (address.is_link_local or address.is_unspecified or address.is_loopback)]
    address = next((address for address in usable if address.version == 4), usable[0] if usable else None)
    if address is None or not discovery_info.port:
        return None
    host = str(address) if address.version == 4 else f'[{address}]'
    return f'http://{host}:{discovery_info.port}'


def same_url(first, second):
    """Whether two EOS addresses name the same server, ignoring case and a trailing slash."""
    return str(first or '').strip().rstrip('/').lower() == str(second or '').strip().rstrip('/').lower()


def follows_address_changes(url):
    """Whether an entry may take a new address from mDNS: only an IP address changes, a name keeps working."""
    try:
        ipaddress.ip_address(urlsplit(str(url)).hostname or '')
    except ValueError:
        return False
    return True


async def async_announced(hass, entry, discovery_info):
    """Keep the entry in line with an announced EOS; returns what was done, for logs and tests.

    The EOS of the entry is the one with its id; an entry set up by hand (id ``DOMAIN``) gets the id of
    the EOS at its address. A new IP address is taken only if EOS answers there; an address with a host
    name stays. Another EOS is left alone: the integration controls one site."""
    identity, url = instance_id(discovery_info), discovered_url(discovery_info)
    if identity is None or url is None:
        return 'ignored'
    current = global_options(entry).get('eos_url')
    if entry.unique_id != identity:
        if entry.unique_id == DOMAIN and same_url(current, url):
            hass.config_entries.async_update_entry(entry, unique_id=identity)
            return 'recognized'
        return 'other'
    if same_url(current, url) or not follows_address_changes(current):
        return 'unchanged'
    if await hass.async_add_executor_job(eos_health, url) != 'ok':
        return 'unreachable'
    # The options override the data (``entry_options``); the address may be in both.
    changes = {'data': {**entry.data, 'eos_url': url}}
    if 'eos_url' in entry.options:
        changes['options'] = {**entry.options, 'eos_url': url}
    _LOGGER.info('EOS has a new address, the entry follows it')
    hass.config_entries.async_update_entry(entry, **changes)
    return 'moved'


async def async_follow_announcements(hass, entry):
    """Browse for EOS while the entry is loaded; nothing without the zeroconf integration of HA."""
    if 'zeroconf' not in hass.config.components:
        return
    from homeassistant.components import zeroconf
    from homeassistant.components.zeroconf.discovery import info_from_service
    from zeroconf import ServiceStateChange
    from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo

    shared = await zeroconf.async_get_async_instance(hass)

    async def resolve(name):
        service = AsyncServiceInfo(SERVICE_TYPE, name)
        if not await service.async_request(shared.zeroconf, RESOLVE_TIMEOUT_MS):
            return
        if (discovery_info := info_from_service(service)) is not None:
            await async_announced(hass, entry, discovery_info)

    @callback
    def changed(zeroconf, service_type, name, state_change):  # noqa: ARG001 - signature of the browser
        if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
            entry.async_create_background_task(hass, resolve(name), 'EOS announcement')

    browser = AsyncServiceBrowser(shared.zeroconf, SERVICE_TYPE, handlers=[changed])
    entry.async_on_unload(browser.async_cancel)
