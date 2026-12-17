"""Shared identity for native Home Assistant entities."""
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .bridge.devices import (appliance_device, appliance_identifier, appliance_rows, device_info, device_subentries,
                             names_device, site_devices)
from .const import DOMAIN
from .energy.sdk.failures import BackendError

# Settings changed rarely appear under "Configuration" on the device page, technical status under
# "Diagnostic". Daily controls (control, target SoC, departure, PV and fast charging) stay controls.
CATEGORIES = {
    **dict.fromkeys(('battery_min_soc', 'battery_max_soc', 'battery_pv_support', 'battery_pv_start',
                     'battery_pv_min_soc', 'battery_pv_wait_s', 'battery_pv_surplus_w', 'reserve_w',
                     'regulation_interval_s', 'phase_auto'), EntityCategory.CONFIG),
    **dict.fromkeys(('battery_limits_confirmed', 'release_pending', 'plan_current', 'car_soc_factor'),
                    EntityCategory.DIAGNOSTIC),
}

# Entities whose name names the storage or the vehicle. On their own device they use the translation
# ``own_<key>`` without it ("Ladestand" on "Hausakku"), on the hub ``<key>`` ("Speicher-SoC"). Only the
# name changes: unique id and entity id stay.
OWN_NAMES = frozenset({
    'battery', 'battery_charge', 'battery_discharge', 'battery_soc', 'battery_mode', 'battery_limits_confirmed',
    'control_battery', 'battery_pv_support', 'battery_pv_start', 'battery_min_soc', 'battery_max_soc',
    'battery_pv_min_soc', 'control_vehicle', 'car', 'car_soc', 'car_soc_factor', 'car_mode', 'car_status'})


class EnergyEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, key, device=None):
        """``device`` overrides the device that follows from the key (see ``bridge/devices.py``)."""
        super().__init__(coordinator)
        self.key = key
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_entity_category = CATEGORIES.get(key)
        devices = site_devices(coordinator)
        device = device or devices.for_key(key)
        self._attr_device_info = device_info(device, devices.hub)
        if key in OWN_NAMES and names_device(device, devices.hub):
            self._attr_translation_key = f"own_{key}"
        # The subentry of its device; None on the hub (see ``add_entities``).
        self.subentry_id = device_subentries(coordinator.entry).get(device.identifier)

    def change_source(self):
        """Who triggered the running service call: a person, an automation or script, or HA itself.

        Only the kind is reported, never a user identity."""
        context = self._context
        if context is not None and context.parent_id:
            return 'entity:automation'
        return 'entity:user' if context is not None and context.user_id else 'entity:system'

    @property
    def available(self):
        return super().available and not self.coordinator.closing


class ApplianceEntity(EnergyEntity):
    """One value or setting of a household appliance, on the device of the appliance.

    The stored appliance stays the only copy of its settings; changes go through the appliance service.
    """
    category = None

    def __init__(self, coordinator, row, key):
        entry_id = coordinator.entry.entry_id
        super().__init__(coordinator, key, appliance_device(entry_id, row))
        self.identity = row['id']
        self._attr_unique_id = f"{appliance_identifier(entry_id, self.identity)}_{key}"
        self._attr_translation_key = f"appliance_{key}"
        self._attr_entity_category = self.category

    @property
    def row(self):
        """The appliance in the current snapshot; None once it is removed or unknown."""
        return next((row for row in appliance_rows(self.coordinator.data) or () if row['id'] == self.identity), None)

    @property
    def available(self):
        return super().available and self.row is not None

    async def change(self, **values):
        try:
            await self.coordinator.async_appliance_change(self.identity, values, source=self.change_source())
        except BackendError as error:
            # Reason and field names come from fixed allow-lists, never from submitted values.
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key='invalid_settings',
                                         translation_placeholders={'reason': error.reason,
                                                                   'fields': ','.join(error.fields)}) from error
        except (ValueError, OSError, TimeoutError) as error:
            raise HomeAssistantError('Appliance change was not confirmed') from error


def add_entities(async_add_entities, entities):
    """Add entities, each with the subentry of its device.

    Home Assistant links a device to the subentry its entities are added with, and moves it when one is
    added with another subentry; the integration page then lists the device in that subentry's card."""
    groups = {}
    for entity in entities:
        groups.setdefault(entity.subentry_id, []).append(entity)
    for subentry_id, group in groups.items():
        async_add_entities(group, config_subentry_id=subentry_id)


def track_appliances(coordinator, entry, async_add_entities, create):
    """Add the entities of each appliance once it appears in its subentry; ``create(row)`` returns them.

    The subentry follows the snapshot (``bridge/appliance_entries.py``) before this listener runs. A
    removed appliance loses its entities together with its device (``bridge/devices.py``); a subentry
    deleted on the integration page takes them as well, and they come back with its new subentry while
    the appliance stays, e.g. because it runs.
    """
    added = {}

    @callback
    def update():
        rows = appliance_rows(coordinator.data)
        if rows is None:
            return
        subentries = device_subentries(entry)
        current = {row['id']: subentries.get(appliance_identifier(entry.entry_id, row['id'])) for row in rows}
        for identity in set(added) - set(current):
            del added[identity]
        new = [row for row in rows if current[row['id']] is not None and added.get(row['id']) != current[row['id']]]
        if new:
            added.update((row['id'], current[row['id']]) for row in new)
            add_entities(async_add_entities, [entity for row in new for entity in create(row)])

    update()
    entry.async_on_unload(coordinator.async_add_listener(update))
