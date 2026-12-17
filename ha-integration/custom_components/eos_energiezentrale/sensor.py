"""Native metering, SoC estimates, EOS modes and every value of the start page tiles."""
from datetime import datetime, timedelta, timezone

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass

from .bridge.devices import names_device, site_devices
from .energy.sdk.values import instant
from .energy.views.overview_layout import DEFAULT_ENTITIES, VEHICLE_TILE, entity_items, tile_key
from .entity import ApplianceEntity, EnergyEntity, add_entities, track_appliances

SENSORS = {
    "solar": ("kW", "power"), "house": ("kW", "power"), "heat": ("kW", "power"),
    "grid": ("kW", "power"), "car": ("kW", "power"), "battery": ("kW", "power"), "house_total": ("kW", "power"),
    "battery_charge": ("kW", "power"), "battery_discharge": ("kW", "power"),
    "battery_soc": ("%", "battery"), "car_soc": ("%", "battery"),
    "car_soc_factor": (None, None), "price": ("ct/kWh", None),
    "battery_mode": (None, None), "car_mode": (None, None), "car_status": (None, None),
}


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator=entry.runtime_data
    entities=[EnergySensor(coordinator,key) for key in SENSORS]
    for identity,app,_ in getattr(coordinator.app,"controllers",[]):
        entities.extend(VehicleSensor(coordinator,identity,app.config.options["vehicle_name"],key)
                        for key in ("car","car_soc","car_soc_factor","car_mode","car_status"))
    data = coordinator.data or {}
    for item in entity_items(data.get("features"), data.get("vehicles")):
        fields = ("range_km", "reached_at") if item["id"] == "vehicle" else (None,)
        kind = BatteryOutlookSensor if item["id"] == "battery_outlook" else TileSensor
        entities.extend(kind(coordinator, item, field) for field in fields)
    devices = site_devices(coordinator)
    if len(devices.storages) > 1:
        # The group values stay on the hub; each storage shows its own reading on its device.
        entities.extend(StorageSensor(coordinator, device, key) for device in devices.storages for key in STORAGE_SENSORS)
    add_entities(async_add_entities, entities)
    track_appliances(coordinator, entry, async_add_entities,
                     lambda row: [ApplianceState(coordinator, row, "state"), ApplianceNextStart(coordinator, row, "next_start")])


# Values of a vehicle; on the hub their name carries the vehicle name.
VEHICLE_SENSOR_KEYS = frozenset({"car", "car_soc", "car_soc_factor", "car_mode", "car_status"})


# Main value, unit, device class and state class of each tile kind; other fields become attributes.
ENERGY = ("kwh", "kWh", SensorDeviceClass.ENERGY, SensorStateClass.TOTAL)
MONEY = ("eur", "EUR", SensorDeviceClass.MONETARY, SensorStateClass.TOTAL)
PERCENT = ("percent", "%", None, SensorStateClass.MEASUREMENT)
TILE_SENSORS = {
    "consumption": ENERGY, "pv_energy": ENERGY, "grid_energy": ENERGY, "battery_energy": ENERGY,
    "cost": MONEY, "grid_cost": MONEY, "battery_cost": MONEY, "net_cost": MONEY, "feed_in": MONEY, "savings": MONEY,
    # Savings of everything except vehicle charging; the vehicle part is the savings sensor of the car.
    "savings_split": ("other_eur", "EUR", SensorDeviceClass.MONETARY, SensorStateClass.TOTAL),
    # The whole previous period and a projection are no running totals.
    "cost_compare": ("previous_eur", "EUR", SensorDeviceClass.MONETARY, None),
    "cost_forecast": ("eur", "EUR", SensorDeviceClass.MONETARY, None),
    "grid_price": ("price_ct", "ct/kWh", None, SensorStateClass.MEASUREMENT),
    "autarky": PERCENT, "self_consumption": PERCENT,
    "co2_savings": ("kg", "kg", SensorDeviceClass.WEIGHT, SensorStateClass.TOTAL),
    "pv_today": ENERGY, "pv_tomorrow": ("kwh", "kWh", SensorDeviceClass.ENERGY, None),
    "cheapest_window": ("start", None, SensorDeviceClass.TIMESTAMP, None),
    "battery_outlook": ("time", None, SensorDeviceClass.TIMESTAMP, None),
    "next_event": ("time", None, SensorDeviceClass.TIMESTAMP, None),
    "range_km": ("range_km", "km", SensorDeviceClass.DISTANCE, SensorStateClass.MEASUREMENT),
    "reached_at": ("reached_at", None, SensorDeviceClass.TIMESTAMP, None),
}
FIXED_CONSUMERS = ("total", "house", "heat", "car")


def tile_translation_key(item, field=None):
    """Translation of a tile sensor: kind, period and consumer; vehicles by name placeholder."""
    if item["id"] == "vehicle":
        return f"tile_vehicle_{field}"
    parts = ["tile", item["id"], item.get("period")]
    consumer = item.get("consumer")
    if consumer is not None:
        parts.append(consumer if consumer in FIXED_CONSUMERS else "vehicle")
    return "_".join(part for part in parts if part)


# Tiles about the storage: its energy, its cost and when it is full or empty.
STORAGE_TILES = frozenset({"battery_energy", "battery_cost", "battery_outlook"})


def tile_device(coordinator, item):
    """The device a tile describes: the storage, a vehicle, or the hub for the whole site.

    Range, charging goal, consumption, cost and savings of a vehicle belong to that vehicle; the
    storage tiles to the only storage (a group of several stays on the hub, like its values).
    """
    devices = site_devices(coordinator)
    if item["id"] in STORAGE_TILES:
        return devices.storage
    consumer = item.get("consumer") or ""
    if consumer.startswith("car/"):
        return devices.vehicle(consumer[4:])
    if item["id"] == VEHICLE_TILE or consumer == "car":
        # The only vehicle: a single wallbox, or a fleet with one vehicle.
        return devices.primary if devices.primary and len(devices.vehicles) == 1 else devices.hub
    return devices.hub


class TileSensor(EnergyEntity, SensorEntity):
    """One value of a start page tile; month and year values follow a slower background refresh."""

    def __init__(self, coordinator, item, field=None):
        key = tile_key(item)
        super().__init__(coordinator, f"tile_{key}{'_' + field if field else ''}", tile_device(coordinator, item))
        self.item, self.tile = item, key
        self.spec = TILE_SENSORS[field or item["id"]]
        self._attr_translation_key = tile_translation_key(item, field)
        consumer = item.get("consumer") or ""
        if names_device(tile_device(coordinator, item), site_devices(coordinator).hub):
            # On the device it describes the name leaves storage or vehicle out ("Kosten heute" on "E-Auto").
            self._attr_translation_key = "own_" + tile_translation_key({**item, "consumer": None}, field)
        elif consumer.startswith("car/") or item["id"] == "vehicle":
            names = {option.get("id"): option.get("name") for option in (coordinator.data or {}).get("vehicles") or []}
            self._attr_translation_placeholders = {"vehicle": str(names.get(consumer[4:]) or (coordinator.data or {}).get("vehicle_name")
                                                                  or coordinator.app.config.options.get("vehicle_name") or "E-Auto")}
        _, unit, device_class, state_class = self.spec
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._attr_state_class = state_class
        if unit is not None:
            self._attr_suggested_display_precision = 0 if unit == "km" else 2 if unit in ("EUR", "kWh") else 1
        self._attr_entity_registry_enabled_default = key in DEFAULT_ENTITIES or item["id"] == "vehicle"

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.coordinator.register_tile_entity(self.item)

    async def async_will_remove_from_hass(self):
        self.coordinator.unregister_tile_entity(self.item)
        await super().async_will_remove_from_hass()

    @property
    def value(self):
        return self.coordinator.tile_value(self.tile) or {}

    @property
    def native_value(self):
        field = self.spec[0]
        raw = self.value.get(field) if self.value.get("available") else None
        if raw is None:
            return None
        return instant(raw) if self.device_class == SensorDeviceClass.TIMESTAMP else raw

    @property
    def last_reset(self):
        """Start of the running day, month or year for totals that restart each period."""
        if self.state_class != SensorStateClass.TOTAL:
            return None
        now = datetime.now(self.coordinator.app.config.zone)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        period = self.item.get("period", "day")
        return start.replace(day=1) if period == "month" else start.replace(month=1, day=1) if period == "year" else start

    @property
    def extra_state_attributes(self):
        field = self.spec[0]
        return {key: value for key, value in self.value.items() if key not in ("available", field) and value is not None} or None


# "Voll oder leer um" keeps its time while the forecast moves by less than this.
OUTLOOK_HOLD_S = 300


class BatteryOutlookSensor(TileSensor):
    """When the storage is full or empty next, as a calm timestamp.

    Each new state is a logbook entry of the storage. The time is rounded down to the minute and kept
    while the forecast moves it by less than ``OUTLOOK_HOLD_S`` and while it is already due: reached
    within the current forecast row, the time is "now" at every poll. A new state follows a real move
    and a change between full, empty and steady. The SoC of a steady storage is left out, as it changes
    with every poll and the SoC sensor shows it.
    """
    held = None

    @property
    def native_value(self):
        value = super().native_value
        if value is None:
            self.held = None
            return None
        value = value.replace(second=0, microsecond=0)
        state, held = self.value.get("state"), self.held
        if held is not None and held[0] == state:
            due = datetime.now(timezone.utc)
            if abs(value - held[1]) < timedelta(seconds=OUTLOOK_HOLD_S) or (value <= due and held[1] <= due):
                return held[1]
        self.held = (state, value)
        return value

    @property
    def extra_state_attributes(self):
        attributes = super().extra_state_attributes or {}
        if attributes.get("state") == "steady":
            attributes.pop("soc", None)
        return attributes or None


class EnergySensor(EnergyEntity, SensorEntity):
    def __init__(self, coordinator, key, device=None):
        super().__init__(coordinator, key, device)
        if key in VEHICLE_SENSOR_KEYS and self._attr_translation_key == key:
            # On the hub the name carries the vehicle; on its own device it is left out (``OWN_NAMES``).
            self._attr_translation_placeholders = {
                "vehicle": "E-Autos" if isinstance(getattr(coordinator.app,"controllers",None),list) else coordinator.app.config.options.get("vehicle_name", "E-Auto").strip()}
        unit, device_class = SENSORS[key]
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        if unit is not None or key == "car_soc_factor":
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_suggested_display_precision = 2 if unit == "kW" else 1

    @property
    def native_value(self):
        live = (self.coordinator.data or {}).get("live", {})
        value = live.get("car_soc" if self.key == "car_soc_factor" else self.key)
        if value is None:
            return None
        if self.key == "car_soc_factor":
            return value / 100
        return value / 1000 if self.native_unit_of_measurement == "kW" else value

    @property
    def extra_state_attributes(self):
        if self.key in {"car_soc", "car_soc_factor"}:
            return {"source": (self.coordinator.data or {}).get("live", {}).get("soc_source")}
        return None


class VehicleSensor(EnergySensor):
    """Stable per-vehicle entities in addition to the aggregate charger power."""
    def __init__(self,coordinator,identity,name,key):
        super().__init__(coordinator,key,site_devices(coordinator).vehicle(identity))
        self.identity=identity
        self._attr_unique_id=f"{coordinator.entry.entry_id}_vehicle_{identity}_{key}"
        if self._attr_translation_key==key:
            # Without a device of its own the vehicle stays named on the hub.
            self._attr_translation_placeholders={"vehicle":name}

    @property
    def vehicle_live(self):
        return next((item["live"] for item in (self.coordinator.data or {}).get("vehicles",[])
                     if item["id"]==self.identity),{})

    @property
    def native_value(self):
        value=self.vehicle_live.get("car_soc" if self.key=="car_soc_factor" else self.key)
        if value is None:
            return None
        if self.key=="car_soc_factor":
            return value/100
        return value/1000 if self.native_unit_of_measurement=="kW" else value

    @property
    def extra_state_attributes(self):
        return {"vehicle_id":self.identity,"source":self.vehicle_live.get("soc_source")}


# Own reading of one storage of a group: key of the device row in ``battery_group`` and unit.
STORAGE_SENSORS = {"battery_soc": ("soc", "%", "battery"), "battery_charge": ("charge", "kW", "power"),
                   "battery_discharge": ("discharge", "kW", "power")}


class StorageSensor(EnergyEntity, SensorEntity):
    """SoC and power of one storage of a group, read by its own plugin; unknown while unreadable."""

    def __init__(self, coordinator, device, key):
        super().__init__(coordinator, key, device)
        self.storage = device.identifier.removeprefix(f"{coordinator.entry.entry_id}_storage_")
        self._attr_unique_id = f"{device.identifier}_{key}"
        self.field, unit, device_class = STORAGE_SENSORS[key]
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 2 if unit == "kW" else 1

    @property
    def reading(self):
        group = (self.coordinator.data or {}).get("battery_group")
        rows = group.get("devices") if isinstance(group, dict) else None
        return next((row for row in rows or () if isinstance(row, dict) and row.get("id") == self.storage), None)

    @property
    def native_value(self):
        row = self.reading
        value = row.get(self.field) if row is not None else None
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return None
        return value / 1000 if self.native_unit_of_measurement == "kW" else value


# States of an appliance as the panel shows them (energy/control/appliances.py, ``Appliances._view``).
APPLIANCE_STATES = ["off", "waiting", "planned", "due", "starting", "running", "stopping", "failed", "missed"]


class ApplianceState(ApplianceEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = APPLIANCE_STATES

    @property
    def native_value(self):
        row = self.row
        return row["state"] if row is not None and row.get("state") in APPLIANCE_STATES else None


class ApplianceNextStart(ApplianceEntity, SensorEntity):
    """Start of the run EOS plans next; unknown while no run is planned or once it started."""
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def planned(self):
        row = self.row
        return row if row is not None and row.get("state") in ("planned", "due") else None

    @property
    def native_value(self):
        row = self.planned
        return instant(row["start"]) if row is not None else None

    @property
    def extra_state_attributes(self):
        row = self.planned
        return {"end": row["end"]} if row is not None else None
