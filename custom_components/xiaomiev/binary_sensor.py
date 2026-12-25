"""Vehicle indicators. HA's lock binary sensor is ON when unlocked."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass as DC
from homeassistant.components.binary_sensor import BinarySensorEntity

from .entity import EVEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    indicators = (
        {"unlocked": DC.LOCK, "trunk": DC.OPENING, "ac": DC.RUNNING}
        if coordinator.is_cloud
        else {"charging": DC.BATTERY_CHARGING, "sentry": None}
    )
    async_add_entities(
        EVIndicator(coordinator, key, device_class)
        for key, device_class in indicators.items()
    )


class EVIndicator(EVEntity, BinarySensorEntity):
    def __init__(self, coordinator, key, device_class):
        super().__init__(coordinator, key)
        self._attr_device_class = device_class

    @property
    def is_on(self):
        return self.coordinator.data.get(self.key)
