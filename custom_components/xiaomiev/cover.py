"""Power trunk with explicit open/close, not a generic toggle switch."""

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)

from .entity import EVEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([EVTrunk(entry.runtime_data, "power_trunk")])


class EVTrunk(EVEntity, CoverEntity):
    _attr_device_class = CoverDeviceClass.DOOR
    _attr_supported_features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE

    @property
    def is_closed(self):
        opened = self.coordinator.data.get("trunk")
        return None if opened is None else not opened

    @property
    def is_opening(self):
        return self.coordinator.data.get("trunk_state") == "opening"

    @property
    def is_closing(self):
        return self.coordinator.data.get("trunk_state") == "closing"

    async def async_open_cover(self, **kwargs):
        await self.coordinator.control("trunk", True)

    async def async_close_cover(self, **kwargs):
        await self.coordinator.control("trunk", False)
