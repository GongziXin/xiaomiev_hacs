"""Choose a provider, authenticate and bind one vehicle to a config entry."""

import hashlib
import re

import aiohttp
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
from homeassistant.helpers.selector import (
    QrCodeSelector,
    QrCodeSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import ApiError, AuthError, MateClient, base_url
from .cloud import CaptchaRequired, CloudClient, Passport, new_device_id
from .const import CLOUD, CLOUD_OPTIONS, DEFAULT_INTERVAL, DOMAIN, MATE, MATE_OPTIONS
from .schema import p

SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _required_secret(name: str):
    # 2026.8 only supports the password selector, not the extra secret marker.
    return p.Required(p.Secret(name) if hasattr(p, "Secret") else name)


class XiaomiEVFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self.session = None
        self.config = {}
        self._qr_task = None
        self._pending_credentials = None
        self._captcha_image = None

    @callback
    def async_remove(self):
        self._close_login()

    def _close_login(self):
        if self._qr_task is not None:
            self._qr_task.cancel()
            self._qr_task = None
        if self.session:
            self.session.detach()
            self.session = None

    def _new_login(self):
        self._close_login()
        self.session = async_create_clientsession(
            self.hass,
            auto_cleanup=False,
            cookie_jar=aiohttp.CookieJar(quote_cookie=False),
        )
        self.passport = Passport(self.session)

    def _existing_entry(self):
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    def _configure_cloud(self, user_input):
        old = entry.data if (entry := self._existing_entry()) else {}
        device_id = (
            user_input.get("device_id", "").strip()
            or old.get("device_id")
            or new_device_id()
        )
        if not re.fullmatch("[a-zA-Z0-9_-]{8,64}", device_id):
            return False
        self.config = {"provider": CLOUD, "device_id": device_id}
        return True

    async def async_step_user(self, user_input=None):
        return self.async_show_menu(step_id="user", menu_options=["qr", CLOUD, MATE])

    async def async_step_reauth(self, entry_data):
        if entry_data["provider"] == MATE:
            return await self.async_step_mate()
        return self.async_show_menu(step_id="reauth", menu_options=["qr", CLOUD])

    async def async_step_reconfigure(self, user_input=None):
        """Replace credentials without changing the bound vehicle or entity IDs."""
        return await self.async_step_reauth(self._get_reconfigure_entry().data)

    async def _wait_for_phone(self):
        # The user may close the dialog without ever collecting the result.
        try:
            return await self.passport.wait_qr()
        except ApiError:
            return None

    async def async_step_qr(self, user_input=None):
        errors = {}
        task = self._qr_task
        refresh = task is None or (
            user_input is not None and user_input.get("refresh", False)
        )
        if task is not None and user_input is not None and not refresh:
            if not self._configure_cloud(user_input):
                errors["device_id"] = "invalid_device"
            elif not task.done():
                errors["base"] = "qr_pending"
            elif task.cancelled() or not (auth := task.result()):
                errors["base"] = "qr_failed"
                refresh = True
            else:
                self._qr_task = None
                return await self._finish_discovery(auth)
        if refresh:
            self._new_login()
            try:
                self._qr_url = await self.passport.start_qr()
            except ApiError:
                return self.async_abort(reason="qr_unavailable")
            if self.session is None:  # The dialog closed while fetching the QR code.
                return self.async_abort(reason="qr_unavailable")
            self._qr_task = self.hass.async_create_background_task(
                self._wait_for_phone(), "xiaomiev QR approval"
            )
        return self.async_show_form(
            step_id="qr",
            data_schema=p.Schema(
                {
                    p.Optional("qr_code"): QrCodeSelector(
                        QrCodeSelectorConfig(data=self._qr_url, scale=5)
                    ),
                    p.Optional("device_id"): str,
                    p.Optional("refresh", default=False): bool,
                }
            ),
            errors=errors,
        )

    async def async_step_mate(self, user_input=None):
        errors = {}
        old = entry.data if (entry := self._existing_entry()) else {}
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
        if user_input is not None:
            if not self._configure_cloud(user_input):
                errors["device_id"] = "invalid_device"
            else:
                self._new_login()
                try:
                    self._pending_credentials = (
                        user_input["username"].strip(),
                        user_input["password"],
                    )
                    auth = await self.passport.start(*self._pending_credentials)
                    if auth is None:
                        return await self.async_step_sms()
                    return await self._discover(auth)
                except CaptchaRequired as challenge:
                    self._captcha_image = challenge.image
                    return await self.async_step_captcha()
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

    async def async_step_captcha(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                auth = await self.passport.start(
                    *self._pending_credentials, captcha=user_input["code"].strip()
                )
                self._pending_credentials = None
            except CaptchaRequired as challenge:
                self._captcha_image = challenge.image
                errors["base"] = "invalid_captcha"
            except AuthError:
                errors["base"] = "invalid_auth"
            except ApiError:
                errors["base"] = "cannot_connect"
            else:
                if auth is None:
                    return await self.async_step_sms()
                return await self._finish_discovery(auth)
        return self.async_show_form(
            step_id="captcha",
            data_schema=p.Schema({_required_secret("code"): SECRET}),
            errors=errors,
            description_placeholders={"captcha_image": self._captcha_image or ""},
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
                return await self._finish_discovery(auth)
        return self.async_show_form(
            step_id="sms",
            data_schema=p.Schema({_required_secret("code"): SECRET}),
            errors=errors,
        )

    async def _finish_discovery(self, auth):
        try:
            return await self._discover(auth)
        except AuthError:
            return self.async_abort(reason="auth_failed")
        except ApiError:
            return self.async_abort(reason="cannot_connect")

    async def _discover(self, auth):
        self.config.update(auth)
        self.cars = await CloudClient(self.session, self.config).vehicles()
        return await self.async_step_vehicle()

    async def async_step_vehicle(self, user_input=None):
        if entry := self._existing_entry():
            if (
                entry.domain != DOMAIN
                or entry.data["provider"] != self.config["provider"]
                or entry.data["vid"] not in self.cars
                or entry.data.get("userId") != self.config.get("userId")
            ):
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
        keys = (
            CLOUD_OPTIONS
            if self.config_entry.data["provider"] == CLOUD
            else MATE_OPTIONS
        )
        for key in keys:
            fields[p.Required(key, default=options.get(key, False))] = bool
        return self.async_show_form(step_id="init", data_schema=p.Schema(fields))
