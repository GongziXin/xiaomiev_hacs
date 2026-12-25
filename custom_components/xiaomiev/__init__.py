"""Xiaomi EV for Home Assistant."""

from homeassistant.config_entries import ConfigEntries
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CLOUD
from .coordinator import EVCoordinator, EVEntry

# Older Core requires a boolean result for both setup and unload.
_LEGACY_ENTRY_API = not hasattr(ConfigEntries, "async_unload_platforms_or_raise")


def platforms(entry: EVEntry):
    result = [Platform.SENSOR, Platform.BINARY_SENSOR]
    if entry.data["provider"] == CLOUD:
        if entry.options.get("gps"):
            result.append(Platform.DEVICE_TRACKER)
        if entry.options.get("climate"):
            result.append(Platform.CLIMATE)
    return result


async def async_setup_entry(hass: HomeAssistant, entry: EVEntry) -> bool | None:
    coordinator = EVCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    coordinator.platforms = platforms(entry)
    await hass.config_entries.async_forward_entry_setups(entry, coordinator.platforms)
    return True if _LEGACY_ENTRY_API else None


async def async_unload_entry(hass: HomeAssistant, entry: EVEntry) -> bool | None:
    # Options may already contain new values, unload the platforms actually loaded.
    loaded = entry.runtime_data.platforms
    if _LEGACY_ENTRY_API:
        return await hass.config_entries.async_unload_platforms(entry, loaded)
    await hass.config_entries.async_unload_platforms_or_raise(entry, loaded)
    return None
