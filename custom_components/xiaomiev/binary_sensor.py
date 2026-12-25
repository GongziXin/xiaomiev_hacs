"""Vehicle indicators. HA's lock binary sensor is ON when unlocked."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass as DC
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.const import EntityCategory

from .entity import EVEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    indicators = (
        {
            "unlocked": DC.LOCK,
            "trunk": DC.OPENING,
            "ac": DC.RUNNING,
            "remote_start": DC.RUNNING,
            "defrost": DC.RUNNING,
            "max_cooling": DC.RUNNING,
            "max_heating": DC.RUNNING,
            "parked": None,
            "window_open": DC.WINDOW,
        }
        if coordinator.is_cloud
        else {"charging": DC.BATTERY_CHARGING, "sentry": None}
    )
    indicators["connected"] = DC.CONNECTIVITY
    async_add_entities(
        EVIndicator(coordinator, key, device_class)
        for key, device_class in indicators.items()
    )


class EVIndicator(EVEntity, BinarySensorEntity):
    def __init__(self, coordinator, key, device_class):
        super().__init__(coordinator, key)
        self._attr_device_class = device_class
        if key == "connected":
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self):
        return self.key == "connected" or super().available

    @property
    def is_on(self):
        if self.key == "connected":
            return self.coordinator.last_update_success
        return self.coordinator.data.get(self.key)
