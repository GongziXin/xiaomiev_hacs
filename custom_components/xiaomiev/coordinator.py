"""One polling and command queue per vehicle."""

import asyncio
import logging
from datetime import timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import ApiError, AuthError, MateClient
from .cloud import CloudClient
from .const import CLOUD, DEFAULT_INTERVAL, DOMAIN


class EVCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass, entry):
        super().__init__(
            hass,
            logger=logging.getLogger(__name__),
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(
                seconds=entry.options.get("interval", DEFAULT_INTERVAL)
            ),
            always_update=False,
        )
        self.lock = asyncio.Lock()
        self.vid = entry.data["vid"]
        self.is_cloud = entry.data["provider"] == CLOUD
        if self.is_cloud:
            session = async_create_clientsession(
                hass, cookie_jar=aiohttp.CookieJar(quote_cookie=False)
            )
            self.client = CloudClient(
                session, entry.data, gps=entry.options.get("gps", False)
            )
        else:
            self.client = MateClient(async_get_clientsession(hass), entry.data)

    async def _async_update_data(self):
        async with self.lock:
            try:
                data = await self.client.status(self.vid)
            except AuthError as err:
                raise ConfigEntryAuthFailed("Vehicle authorization expired") from err
            except ApiError as err:
                raise UpdateFailed(str(err)) from err
            if not any(value is not None for value in data.values()):
                raise UpdateFailed("No vehicle data returned")
            return data

    async def set_climate(self, key, value):
        if (
            not self.is_cloud
            or not self.config_entry.options.get("climate")
            or not self.last_update_success
        ):
            raise HomeAssistantError("Climate control unavailable")
        async with self.lock:
            try:
                await self.client.set_climate(self.vid, key, value)
            except ApiError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="command_failed"
                ) from err
            self.async_set_updated_data(
                {**self.data, key: bool(value) if key == "ac" else value}
            )


type EVEntry = ConfigEntry[EVCoordinator]
