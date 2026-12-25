"""Manual polling and opt-in vehicle locator actions."""

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory

from .entity import EVEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    entities = [EVRefresh(coordinator, "refresh")]
    if coordinator.is_cloud and entry.options.get("locate"):
        entities.extend(EVLocate(coordinator, key) for key in ("flash", "horn"))
    async_add_entities(entities)


class EVRefresh(EVEntity, ButtonEntity):
    _attr_device_class = ButtonDeviceClass.UPDATE
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self):
        return True

    async def async_press(self):
        await self.coordinator.async_request_refresh()


class EVLocate(EVEntity, ButtonEntity):
    async def async_press(self):
        await self.coordinator.control(self.key, True)
