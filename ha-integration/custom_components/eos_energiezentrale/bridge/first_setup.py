"""EOS devices of a configuration that is not running yet, for the guided first setup.

The panel's commissioning reads the storages and vehicles from the running controller. Before
the entry exists there is none, so a throwaway controller is built from the options in a
temporary directory: the same rows (capacity, charge power, charge rates of fixed-current
chargers) reach EOS as later from the panel. It opens no device connection and writes nothing
of the integration's own files.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from ..energy.adapters.eos_api import EOS
from ..energy.control.fleet import create_controller
from ..energy.eos.setup import EOSSetup
from .commissioning import Commissioning


class _Offline:
    """Home Assistant adapter stand-in: building the rows reads no states."""


def setup_hardware(options):
    """EOS device rows (``Commissioning.hardware``) of ``options`` (blocking, executor)."""
    with TemporaryDirectory(prefix='eos-setup-') as directory:
        app = create_controller(_Offline(), options, Path(directory))
        vehicles = tuple(child for _, child, _ in app.controllers) if hasattr(app, 'controllers') else (app,)
        coordinator = SimpleNamespace(app=app, vehicle_controllers=lambda: vehicles)
        try:
            return Commissioning(coordinator).hardware()
        finally:
            for controller in {app, *vehicles}:
                close = getattr(getattr(controller, 'history', None), 'close', None)
                if callable(close):
                    close()


def eos_setup(options):
    """``EOSSetup`` for the EOS of ``options``."""
    return EOSSetup(EOS(options['eos_url'], options.get('eos_timeout_s')))
