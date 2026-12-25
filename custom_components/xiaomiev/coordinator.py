"""One polling and command queue per vehicle."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import ApiError, AuthError, MateClient
from .cloud import CloudClient, NotParked
from .const import CLOUD, CONTROL_OPTIONS, DEFAULT_INTERVAL, DOMAIN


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
            if not any(
                value is not None for key, value in data.items() if key != "observed_at"
            ):
                raise UpdateFailed("No vehicle data returned")
            return {**data, "last_update": datetime.now(UTC)}

    async def control(self, key, value):
        option = CONTROL_OPTIONS[key]
        async with self.lock:
            if (
                not self.is_cloud
                or not self.config_entry.options.get(option)
                or not self.last_update_success
            ):
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="disabled"
                )
            try:
                if option == "climate":
                    await self.client.set_climate(self.vid, key, value)
                    confirmed = {key: bool(value) if key == "ac" else value}
                else:
                    confirmed = await self.client.control(self.vid, key, value)
            except NotParked as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="not_parked"
                ) from err
            except ApiError as err:
                # Poll again after an uncertain result, never repeat the command.
                self.config_entry.async_create_background_task(
                    self.hass, self.async_request_refresh(), "xiaomiev readback"
                )
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="command_failed"
                ) from err
            if confirmed:
                self.async_set_updated_data({**self.data, **confirmed})


type EVEntry = ConfigEntry[EVCoordinator]
