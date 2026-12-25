"""Choose a provider, authenticate and bind one vehicle to a config entry."""

import hashlib
import re

import aiohttp
from homeassistant import data_entry_flow
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import ApiError, AuthError, MateClient, base_url
from .cloud import CloudClient, Passport, new_device_id
from .const import CLOUD, DEFAULT_INTERVAL, DOMAIN, MATE

# Match HA's own form serializer, even if another integration installed probatio.
if hasattr(data_entry_flow, "probatio"):
    import probatio as p
else:
    import voluptuous as p

SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _required_secret(name: str):
    # 2026.8 only supports the password selector, not the extra secret marker.
    return p.Required(p.Secret(name) if hasattr(p, "Secret") else name)


class XiaomiEVFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self.session = None
        self.config = {}

    @callback
    def async_remove(self):
        if self.session:
            self.session.detach()

    async def async_step_user(self, user_input=None):
        return self.async_show_menu(step_id="user", menu_options=[CLOUD, MATE])

    async def async_step_reauth(self, entry_data):
        if entry_data["provider"] == MATE:
            return await self.async_step_mate()
        return await self.async_step_cloud()

    async def async_step_mate(self, user_input=None):
        errors = {}
        old = self._get_reauth_entry().data if self.source == SOURCE_REAUTH else {}
        if user_input is not None:
            try:
                url = base_url(user_input["url"])
                if old and old["url"] != url:
                    return self.async_abort(reason="wrong_vehicle")
                self.config = {
                    "provider": MATE,
                    "url": url,
                    "api_key": user_input["api_key"].strip(),
                }
                client = MateClient(async_get_clientsession(self.hass), self.config)
                self.cars = await client.vehicles()
            except ValueError:
                errors["url"] = "invalid_url"
            except AuthError:
                errors["base"] = "invalid_auth"
            except ApiError:
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_vehicle()
        return self.async_show_form(
            step_id="mate",
            data_schema=p.Schema(
                {
                    p.Required("url", default=old.get("url", "")): str,
                    _required_secret("api_key"): SECRET,
                }
            ),
            errors=errors,
        )

    async def async_step_cloud(self, user_input=None):
        errors = {}
        old = self._get_reauth_entry().data if self.source == SOURCE_REAUTH else {}
        if user_input is not None:
            device_id = (
                user_input.get("device_id", "").strip()
                or old.get("device_id")
                or new_device_id()
            )
            if not re.fullmatch("[a-zA-Z0-9_-]{8,64}", device_id):
                errors["device_id"] = "invalid_device"
            else:
                if self.session:
                    self.session.detach()
                self.session = async_create_clientsession(
                    self.hass,
                    auto_cleanup=False,
                    cookie_jar=aiohttp.CookieJar(quote_cookie=False),
                )
                self.passport = Passport(self.session)
                self.config = {"provider": CLOUD, "device_id": device_id}
                try:
                    auth = await self.passport.start(
                        user_input["username"].strip(), user_input["password"]
                    )
                    if auth is None:
                        return await self.async_step_sms()
                    return await self._discover(auth)
                except AuthError:
                    errors["base"] = "invalid_auth"
                except ApiError:
                    errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="cloud",
            data_schema=p.Schema(
                {
                    p.Required("username"): str,
                    _required_secret("password"): SECRET,
                    p.Optional("device_id"): str,
                }
            ),
            errors=errors,
        )

    async def async_step_sms(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                auth = await self.passport.verify(user_input["code"].strip())
            except AuthError:
                errors["base"] = "invalid_code"
            except ApiError:
                errors["base"] = "cannot_connect"
            else:
                try:
                    return await self._discover(auth)
                except AuthError:
                    return self.async_abort(reason="auth_failed")
                except ApiError:
                    return self.async_abort(reason="cannot_connect")
        return self.async_show_form(
            step_id="sms",
            data_schema=p.Schema({_required_secret("code"): SECRET}),
            errors=errors,
        )

    async def _discover(self, auth):
        self.config.update(auth)
        self.cars = await CloudClient(self.session, self.config).vehicles()
        return await self.async_step_vehicle()

    async def async_step_vehicle(self, user_input=None):
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if entry.data["vid"] not in self.cars or entry.data.get(
                "userId"
            ) != self.config.get("userId"):
                return self.async_abort(reason="wrong_vehicle")
            return self.async_update_reload_and_abort(entry, data_updates=self.config)
        if not self.cars:
            return self.async_abort(reason="no_vehicles")
        if user_input is None and len(self.cars) > 1:
            choices = {
                v.id: f"{v.name} · {v.model} ({v.id[-4:]})" for v in self.cars.values()
            }
            return self.async_show_form(
                step_id="vehicle",
                data_schema=p.Schema({p.Required("vid"): p.In(choices)}),
            )
        car = (
            self.cars[user_input["vid"]]
            if user_input
            else next(iter(self.cars.values()))
        )
        # Mate IDs are internal to each installation, unlike Xiaomi's vid.
        namespace = (
            hashlib.sha256(self.config["url"].encode()).hexdigest()[:16]
            if self.config["provider"] == MATE
            else CLOUD
        )
        await self.async_set_unique_id(f"{namespace}_{car.id}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=car.name, data={**self.config, "vid": car.id, "model": car.model}
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return XiaomiEVOptions()


class XiaomiEVOptions(OptionsFlowWithReload):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        options = self.config_entry.options
        fields = {
            p.Required(
                "interval", default=options.get("interval", DEFAULT_INTERVAL)
            ): p.All(p.Coerce(int), p.Range(min=60, max=3600))
        }
        if self.config_entry.data["provider"] == CLOUD:
            for key in ("gps", "climate"):
                fields[p.Required(key, default=options.get(key, False))] = bool
        return self.async_show_form(step_id="init", data_schema=p.Schema(fields))
