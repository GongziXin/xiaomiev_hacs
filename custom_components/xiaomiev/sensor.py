"""Read-only vehicle measurements."""

from homeassistant.components.sensor import SensorDeviceClass as DC
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.sensor import SensorStateClass as SC
from homeassistant.const import (
    PERCENTAGE,
    UnitOfLength,
    UnitOfPressure,
    UnitOfTemperature,
)

from .const import COMMON
from .entity import EVEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    extra = (
        ("gear", "target_temp", "window_fl", "window_fr", "window_rl", "window_rr")
        if coordinator.is_cloud
        else ("dynamic_range",)
    )
    async_add_entities(EVSensor(coordinator, key) for key in COMMON + extra)


class EVSensor(EVEntity, SensorEntity):
    def __init__(self, coordinator, key):
        super().__init__(coordinator, key)
        if key == "gear":
            self._attr_icon = "mdi:car-shift-pattern"
            return
        if key == "parking":
            self._attr_icon = "mdi:parking"
            return
        self._attr_state_class = SC.MEASUREMENT
        if key == "battery":
            self._attr_device_class = DC.BATTERY
            self._attr_native_unit_of_measurement = PERCENTAGE
        elif key in ("range", "dynamic_range", "odometer"):
            self._attr_device_class = DC.DISTANCE
            self._attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
            if key == "odometer":
                self._attr_state_class = SC.TOTAL_INCREASING
        elif key.endswith("_temp"):
            self._attr_device_class = DC.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
        elif key.startswith("window_"):
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_icon = "mdi:car-door"
        else:
            self._attr_device_class = DC.PRESSURE
            self._attr_native_unit_of_measurement = UnitOfPressure.BAR

    @property
    def native_value(self):
        return self.coordinator.data.get(self.key)
