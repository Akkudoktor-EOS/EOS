"""Shared pytest fixtures."""
import ipaddress
import socket
from unittest.mock import patch

import pytest

from custom_components.eos_energiezentrale.energy.sdk import diagnostics as plugin_diagnostics

# Fixtures shared by several test modules are registered here instead of imported per module.
from helpers.release import project  # noqa: E402,F401

_resolve = socket.getaddrinfo


def _local_only(host, *args, **kwargs):
    """Tests reach only servers they start themselves on this machine.

    Default settings point at real hosts (e.g. EOS on homeassistant.local). A test must never
    change a real installation, and waiting for name resolution or a connect timeout made such
    tests slow and dependent on the network. Any other host fails at once like an unreachable one.
    """
    name = host.decode() if isinstance(host, bytes) else host
    if name in (None, '', 'localhost'):
        return _resolve(host, *args, **kwargs)
    try:
        address = ipaddress.ip_address(name.split('%')[0])
    except ValueError:
        address = None
    if address is not None and (address.is_loopback or address.is_unspecified):
        return _resolve(host, *args, **kwargs)
    raise socket.gaierror(socket.EAI_NONAME, 'Network access outside this machine is blocked in tests')


@pytest.fixture(autouse=True, scope='session')
def no_external_network():
    with patch('socket.getaddrinfo', _local_only):
        yield


@pytest.fixture
def immediate_notices():
    """Show a brief device failure at once, to inspect the details it retains."""
    with patch.object(plugin_diagnostics, 'DEVICE_READ_GRACE_S', 0):
        yield
