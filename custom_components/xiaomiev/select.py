"""Window presets derived from all four window positions."""

from typing import ClassVar

from homeassistant.components.select import SelectEntity

from .const import WINDOW_MODES
from .entity import EVEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([EVWindows(entry.runtime_data, "windows")])


class EVWindows(EVEntity, SelectEntity):
    _attr_icon = "mdi:car-door"
    _attr_options: ClassVar[list[str]] = list(WINDOW_MODES)

    @property
    def current_option(self):
        return self.coordinator.data.get(self.key)

    async def async_select_option(self, option):
        await self.coordinator.control(self.key, option)
