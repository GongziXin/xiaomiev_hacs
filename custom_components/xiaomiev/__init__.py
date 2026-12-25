"""Xiaomi EV for Home Assistant."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CLOUD
from .coordinator import EVCoordinator, EVEntry


def platforms(entry: EVEntry):
    result = [Platform.SENSOR, Platform.BINARY_SENSOR]
    if entry.data["provider"] == CLOUD:
        if entry.options.get("gps"):
            result.append(Platform.DEVICE_TRACKER)
        if entry.options.get("climate"):
            result.append(Platform.CLIMATE)
    return result


async def async_setup_entry(hass: HomeAssistant, entry: EVEntry) -> None:
    coordinator = EVCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    coordinator.platforms = platforms(entry)
    await hass.config_entries.async_forward_entry_setups(entry, coordinator.platforms)


async def async_unload_entry(hass: HomeAssistant, entry: EVEntry) -> None:
    # Options may already contain new values, unload the platforms actually loaded.
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, entry.runtime_data.platforms
    )
