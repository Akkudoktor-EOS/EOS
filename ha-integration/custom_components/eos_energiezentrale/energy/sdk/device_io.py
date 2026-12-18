"""Restricted HA entity commands and confirmation shared by plugins."""
from datetime import datetime, timezone
from time import monotonic, sleep
from .states import ENTITY
from .failures import PluginParameterError
from .values import instant

class ScopedHardwareAdapter:
    """Expose only the configured entity IDs to a trusted hardware plugin.

    This restricts accidental device writes, not arbitrary Python code execution.
    The adapter is bound only after plugin configuration has been validated.
    """

    def __init__(self, adapter):
        self._adapter = adapter
        self._allowed = frozenset()

    def bind(self, identities):
        self._allowed = frozenset(entity for entity in identities if entity)

    def _check(self, entity):
        if entity not in self._allowed:
            raise PermissionError("Entity is not assigned to this hardware plugin")
        if self._adapter is None:
            raise RuntimeError("Hardware adapter is not connected")

    def state(self, entity):
        self._check(entity)
        return self._adapter.state(entity)

    def set(self, entity, value):
        self._check(entity)
        return self._adapter.set(entity, value)


def entities(defaults, supplied):
    if not isinstance(supplied, dict) or supplied.keys() - defaults.keys():
        raise PluginParameterError("Unbekannte Treiberparameter")
    result = {**defaults, **supplied}
    for name, value in result.items():
        if not value and name == "grid_discharge":
            continue
        domain = defaults[name].split(".")[0] if defaults[name] else "number"
        if not isinstance(value, str) or not ENTITY.fullmatch(value) or not value.startswith(domain + "."):
            raise PluginParameterError('Invalid configured entity',name)
    return result


class DeviceNotReady(RuntimeError):
    """A mode-dependent control entity is still waiting for its next report."""
    def __init__(self, entity):
        super().__init__(f"Waiting for control entity: {entity}")
        self.entity = entity


class DeviceConfirmationError(ValueError):
    """A local control entity did not confirm the requested state."""
    def __init__(self, entity):
        super().__init__(f"Device state not confirmed: {entity}")
        self.entity = entity


# An "off" reported this long after switching on is the result, no longer the state before it.
START_REPORT_S = 10
# A start unconfirmed this long is lost: a switch whose "off" HA never reports again (e.g. a
# Zigbee contactor) would otherwise keep every later stop waiting for a confirmation.
START_EXPIRY_S = 60


class PendingStart:
    """A switch turned on by this driver that Home Assistant does not show as "on" yet.

    Until then "off" proves nothing: the start may still arrive. Stopping is confirmed by an
    "off" reported after the first stop request, or clearly after the start. Reports from the
    future are no evidence. A start still unconfirmed after ``START_EXPIRY_S`` counts as lost.
    """

    def __init__(self):
        self.since = None
        self.stop_sent = None

    def begin(self):
        self.since = datetime.now(timezone.utc)
        self.stop_sent = None

    @staticmethod
    def reported(row):
        """Time of the report of ``row``; None if missing or in the future."""
        reported = instant(row.get('last_reported') or row.get('last_updated'))
        return reported if reported is not None and reported <= datetime.now(timezone.utc) else None

    def observe(self, row):
        """The switch as read; "on" or a later "off" ends the uncertainty."""
        if not self.active():
            return
        reported = self.reported(row)
        if row.get('state') == 'on' or (row.get('state') == 'off' and reported is not None
                                        and (reported - self.since).total_seconds() >= START_REPORT_S):
            self.since = None
            self.stop_sent = None

    def active(self):
        """Whether the own start may still arrive; forgets it after ``START_EXPIRY_S``."""
        if self.since is not None and (datetime.now(timezone.utc) - self.since).total_seconds() >= START_EXPIRY_S:
            self.since = None
            self.stop_sent = None
        return self.since is not None

    def stop(self, ha, entity):
        """Switch off and wait for the confirmation; raises while the start may still arrive.

        A repeated stop also accepts the late confirmation of an earlier request.
        """
        self.observe(ha.state(entity))
        if self.stop_sent is None:
            self.stop_sent = datetime.now(timezone.utc)
        first = self.stop_sent
        ha.set(entity, False)

        def off(row):
            reported = self.reported(row)
            return row.get('state') == 'off' and (not self.active() or reported is not None and reported >= first)
        confirmed_state(ha, entity, off)
        self.since = None
        self.stop_sent = None


def confirmed_state(ha, entity, matches, timeout=5):
    deadline = monotonic() + timeout
    while True:
        row = ha.state(entity)
        if matches(row):
            return row
        if monotonic() >= deadline:
            raise DeviceConfirmationError(entity)
        sleep(0.4)


