"""Opt-in cabin climate control."""

from typing import ClassVar

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.exceptions import ServiceValidationError

from .data import number
from .entity import EVEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([EVClimate(entry.runtime_data, "climate")])


class EVClimate(EVEntity, ClimateEntity):
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes: ClassVar[list[HVACMode]] = [HVACMode.OFF, HVACMode.HEAT_COOL]
    _attr_min_temp = 16
    _attr_max_temp = 32
    _attr_target_temperature_step = 0.5
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    @property
    def native_current_temperature(self):
        return self.coordinator.data.get("inside_temp")

    @property
    def native_target_temperature(self):
        return self.coordinator.data.get("target_temp")

    # Before the native_* API, Core reads these names directly.
    if not hasattr(ClimateEntity, "native_temperature_unit"):
        _attr_temperature_unit = _attr_native_temperature_unit
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature

    @property
    def hvac_mode(self):
        return {True: HVACMode.HEAT_COOL, False: HVACMode.OFF}.get(
            self.coordinator.data.get("ac")
        )

    async def async_set_hvac_mode(self, hvac_mode):
        if hvac_mode not in self.hvac_modes:
            raise ServiceValidationError("Unsupported HVAC mode")
        await self.coordinator.set_climate("ac", int(hvac_mode != HVACMode.OFF))

    async def async_turn_on(self):
        await self.async_set_hvac_mode(HVACMode.HEAT_COOL)

    async def async_turn_off(self):
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs):
        value = number(kwargs.get(ATTR_TEMPERATURE))
        if value is None or not 16 <= value <= 32 or not (value * 2).is_integer():
            raise ServiceValidationError("Expected 16-32 °C in half-degree steps")
        await self.coordinator.set_climate("target_temp", value)
