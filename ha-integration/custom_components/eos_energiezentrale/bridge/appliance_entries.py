"""Household appliances as config subentries, following the file the panel writes.

The stored appliance (``energy/control/appliances.py``) stays the only copy of its settings. Its
subentry only names it (``appliance_id``), so the integration page lists every appliance with
"reconfigure" and "delete" next to storages and vehicles:

- an appliance added in the panel gets a subentry, one removed there loses it, a renamed one
  renames it;
- a subentry deleted on the integration page removes the appliance (refused while it runs; the
  subentry then comes back with the next snapshot);
- a subentry from the first setup carries the settings as ``pending`` until the running
  integration has stored them as an appliance.

Nothing here restarts the control: the update listener reloads only for other changes.
"""
import logging
from types import MappingProxyType

from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import callback

from ..energy.sdk.failures import BackendError
from .configuration import APPLIANCE, unique_id
from .devices import appliance_rows

_LOGGER = logging.getLogger(__name__)


class ApplianceEntries:
    def __init__(self, coordinator):
        self.coordinator = coordinator
        # Appliance ids that had a subentry when last compared; a missing one was deleted by the user.
        self.known = None
        # While a subentry flow stores a new appliance it adds the subentry itself.
        self.paused = 0

    @property
    def hass(self):
        return self.coordinator.hass

    @property
    def entry(self):
        return self.coordinator.entry

    def subentries(self):
        """Subentries of stored appliances by appliance id."""
        return {subentry.data['appliance_id']: subentry for subentry in self.entry.subentries.values()
                if subentry.subentry_type == APPLIANCE and isinstance(subentry.data.get('appliance_id'), str)}

    def pending(self):
        return [subentry for subentry in self.entry.subentries.values()
                if subentry.subentry_type == APPLIANCE and isinstance(subentry.data.get('pending'), dict)]

    @callback
    def sync(self):
        """Follow the appliances of the snapshot (coordinator listener, event loop)."""
        rows = appliance_rows(self.coordinator.data)
        if rows is None or self.paused or self.coordinator.closing:
            # Unknown appliances (e.g. an unreadable file) keep their subentries.
            return
        current = self.subentries()
        if self.known is None:
            self.known = set(current)
        stored = {row['id']: row for row in rows}
        entries = self.hass.config_entries
        for identity, subentry in current.items():
            if identity not in stored:
                # Removed in the panel.
                self.known.discard(identity)
                entries.async_remove_subentry(self.entry, subentry.subentry_id)
            elif subentry.title != str(stored[identity].get('name') or identity):
                entries.async_update_subentry(self.entry, subentry, title=str(stored[identity].get('name') or identity))
        for identity, row in stored.items():
            if identity not in current:
                # Added in the panel.
                self.known.add(identity)
                entries.async_add_subentry(self.entry, ConfigSubentry(
                    data=MappingProxyType({'appliance_id': identity}), subentry_type=APPLIANCE,
                    title=str(row.get('name') or identity), unique_id=unique_id(APPLIANCE, identity)))

    async def async_entry_changed(self):
        """A subentry was added, changed or deleted on the integration page (update listener)."""
        current = set(self.subentries())
        removed = (self.known or set()) - current
        self.known = current | removed
        service = self.coordinator.appliances
        for identity in sorted(removed):
            try:
                await service.async_request({'remove': identity})
            except (BackendError, ValueError, OSError) as error:
                # E.g. running; the next snapshot brings its subentry back.
                _LOGGER.warning('Household appliance was not removed: reason=%s',
                                getattr(error, 'reason', type(error).__name__))
            self.known.discard(identity)
        for subentry in self.pending():
            await self.store(subentry)

    async def store(self, subentry):
        """Store the settings of a subentry from the first setup as an appliance."""
        before = {row['id'] for row in appliance_rows(self.coordinator.data) or ()}
        self.paused += 1
        try:
            result = await self.coordinator.appliances.async_request({'save': dict(subentry.data['pending'])})
        except (BackendError, ValueError, OSError) as error:
            _LOGGER.warning('Household appliance from the setup was not stored: reason=%s',
                            getattr(error, 'reason', type(error).__name__))
            return
        finally:
            self.paused -= 1
        added = [row['id'] for row in result['appliances'] if row['id'] not in before]
        if len(added) != 1:
            return
        identity = added[0]
        (self.known if self.known is not None else set()).add(identity)
        self.hass.config_entries.async_update_subentry(
            self.entry, subentry, data={'appliance_id': identity}, unique_id=unique_id(APPLIANCE, identity))
        # Its device and entities wait for the subentry (``bridge/devices.py``); place them now.
        self.coordinator.async_update_listeners()
