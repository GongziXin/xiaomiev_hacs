"""Opt-in climate shortcuts."""

from homeassistant.components.switch import SwitchEntity

from .entity import EVEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(
        EVSwitch(entry.runtime_data, key)
        for key in ("max_cooling", "max_heating", "defrost")
    )


class EVSwitch(EVEntity, SwitchEntity):
    @property
    def is_on(self):
        return self.coordinator.data.get(self.key)

    async def async_turn_on(self, **kwargs):
        await self.coordinator.control(self.key, True)

    async def async_turn_off(self, **kwargs):
        await self.coordinator.control(self.key, False)
