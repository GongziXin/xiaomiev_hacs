"""Opt-in door lock. The existing binary indicator reports the inverse state."""

from homeassistant.components.lock import LockEntity

from .entity import EVEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([EVLock(entry.runtime_data, "door_lock")])


class EVLock(EVEntity, LockEntity):
    @property
    def is_locked(self):
        unlocked = self.coordinator.data.get("unlocked")
        return None if unlocked is None else not unlocked

    async def async_lock(self, **kwargs):
        await self.coordinator.control("unlocked", False)

    async def async_unlock(self, **kwargs):
        await self.coordinator.control("unlocked", True)
