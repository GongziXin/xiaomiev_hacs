"""Read-only vehicle measurements."""

from homeassistant.components.sensor import SensorDeviceClass as DC
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.sensor import SensorStateClass as SC
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfLength,
    UnitOfPressure,
    UnitOfTemperature,
)

from .const import COMMON, TRUNK_STATES, WINDOWS
from .entity import EVEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    extra = (
        ("gear", "target_temp", *WINDOWS, "last_start", "trunk_state")
        if coordinator.is_cloud
        else ("dynamic_range", "display_range", "observed_at")
    )
    async_add_entities(
        EVSensor(coordinator, key) for key in (*COMMON, *extra, "last_update")
    )


class EVSensor(EVEntity, SensorEntity):
    def __init__(self, coordinator, key):
        super().__init__(coordinator, key)
        if key in ("last_update", "observed_at", "last_start"):
            self._attr_device_class = DC.TIMESTAMP
            if key != "last_start":
                self._attr_entity_category = EntityCategory.DIAGNOSTIC
            return
        if key == "trunk_state":
            self._attr_device_class = DC.ENUM
            self._attr_options = list(TRUNK_STATES)
            self._attr_icon = "mdi:car-back"
            return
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
        elif key in ("range", "dynamic_range", "display_range", "odometer"):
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
    def available(self):
        return self.key == "last_update" or super().available

    @property
    def native_value(self):
        return self.coordinator.data.get(self.key)
