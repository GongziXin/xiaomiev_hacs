"""Opt-in GPS tracking."""

from homeassistant.components.device_tracker import TrackerEntity

from .entity import EVEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([EVTracker(entry.runtime_data, "location")])


class EVTracker(EVEntity, TrackerEntity):
    @property
    def latitude(self):
        return self.coordinator.data.get("location", (None, None))[0]

    @property
    def longitude(self):
        return self.coordinator.data.get("location", (None, None))[1]
