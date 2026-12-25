"""Allowlist non-sensitive metadata only; never export raw config or telemetry."""

from .const import CLOUD_OPTIONS, MATE_OPTIONS


async def async_get_config_entry_diagnostics(hass, entry):
    coordinator = entry.runtime_data
    options = CLOUD_OPTIONS if coordinator.is_cloud else MATE_OPTIONS
    return {
        "provider": entry.data["provider"],
        "interval": coordinator.update_interval.total_seconds(),
        "enabled": [key for key in options if entry.options.get(key)],
        "last_update_success": coordinator.last_update_success,
        "available_fields": sorted(
            key for key, value in coordinator.data.items() if value is not None
        ),
    }
