"""Daily target SoCs and PV tuning parameters."""
from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfTime

from .energy.control.appliances import MAX_DURATION_MIN, STEP_MIN
from .entity import ApplianceEntity, EnergyEntity, add_entities, track_appliances

NUMBERS = {"target_soc": (1, 100, "%"), "pv_target_soc": (1, 100, "%"),
           "battery_min_soc": (0, 99, "%"), "battery_max_soc": (1, 100, "%"),
           "battery_pv_min_soc": (0, 98, "%"), "battery_pv_wait_s": (10, 600, "s"),
           "battery_pv_surplus_w": (1, 5000, "W"),
           "reserve_w": (0, 500, "W"), "regulation_interval_s": (5, 120, "s")}


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    add_entities(async_add_entities, [EnergyNumber(coordinator, key) for key in NUMBERS])
    track_appliances(coordinator, entry, async_add_entities,
                     lambda row: [ApplianceEnergy(coordinator, row, "energy"), ApplianceDuration(coordinator, row, "duration")])


class EnergyNumber(EnergyEntity, NumberEntity):
    _attr_mode = NumberMode.BOX
    _attr_native_step = 1

    def __init__(self, coordinator, key):
        super().__init__(coordinator, key)
        self._attr_native_min_value, self._attr_native_max_value, self._attr_native_unit_of_measurement = NUMBERS[key]

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("settings", {}).get(self.key)

    async def async_set_native_value(self, value):
        if value != int(value):
            raise ValueError("Whole number required")
        await self.coordinator.async_change(settings={self.key: int(value)}, source=self.change_source())


class ApplianceEnergy(ApplianceEntity, NumberEntity):
    """Energy of one run in kWh; stored in Wh. A change is an edit: EOS plans the run anew."""
    category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_device_class = NumberDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_native_min_value, _attr_native_max_value, _attr_native_step = .001, 50, .001

    @property
    def native_value(self):
        row = self.row
        return None if row is None else row["energy_wh"] / 1000

    async def async_set_native_value(self, value):
        await self.change(energy_wh=round(value * 1000))


class ApplianceDuration(ApplianceEntity, NumberEntity):
    """Run time in minutes, in the steps EOS plans in. A change is an edit: EOS plans the run anew."""
    category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value, _attr_native_max_value, _attr_native_step = STEP_MIN, MAX_DURATION_MIN, STEP_MIN

    @property
    def native_value(self):
        row = self.row
        return None if row is None else row["duration_min"]

    async def async_set_native_value(self, value):
        # A fraction is left to the validation of the appliance, which names the field.
        await self.change(duration_min=int(value) if value == int(value) else value)
