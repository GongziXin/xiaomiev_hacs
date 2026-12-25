"""Xiaomi account and EV app protocol, adapted from chhc007/micar_homeassistant."""

import asyncio
import base64
import hashlib
import secrets
import string
import time
from uuid import uuid4

import aiohttp
from yarl import URL

from .api import ApiError, AuthError, check_code, decode, request, vehicle_list
from .const import GPS, IIDS, WINDOW_MODES, WINDOWS
from .data import cloud_status, number


class NotParked(ApiError):
    """The vehicle did not report Park before a control request."""


class CaptchaRequired(ApiError):
    """Xiaomi requires a user-entered image challenge."""

    def __init__(self, image: str):
        super().__init__("Xiaomi image verification required")
        self.image = image


ACTIONS = {
    "flash": ("13.1.1", "workMode"),
    "horn": ("13.1.1", "workMode"),
    "windows": ("5.5.1", "position"),
    "defrost": ("13.10.1", "status"),
    "remote_start": ("13.11.3", None),
}


ACCOUNT = "https://account.xiaomi.com"
API = "https://mobile.iccc.xiaomiev.com/mobile/"
CONTROL = "clientbusiness/IcccCarControlService/"
SID = "iccc_app_api"
UA = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 16; 2509FPN0BC) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
}
DEVICE = {
    "deviceAppVersion": "2.7.0",
    "deviceModel": "2509FPN0BC",
    "deviceOsType": "android",
    "deviceOsVersion": "BP2A.250605.031.A3",
    "deviceVendor": "Xiaomi",
}
HEADERS = {
    **{k.lower(): v for k, v in DEVICE.items()},
    "deviceappversioncode": "26072022",
    "deviceappversionname": DEVICE["deviceAppVersion"],
    "androidsdkversion": "36",
    "accept-language": "zh-CN",
    "devicereleasechannel": "1",
    "devicepackagetype": "1",
}


def new_device_id():
    chars = string.ascii_letters + string.digits
    return (
        "YSFTV"
        + "".join(secrets.choice(chars) for _ in range(8))
        + "_"
        + "".join(secrets.choice(chars + "_-") for _ in range(2))
    )


def trusted_url(url):
    try:
        target = URL(url, encoded=True)
        host = target.host or ""
        if (
            target.scheme == "https"
            and target.user is None
            and target.port == 443
            and any(
                host == d or host.endswith("." + d)
                for d in ("xiaomi.com", "xiaomiev.com", "mi.com")
            )
        ):
            return target
    except ValueError, TypeError:
        pass
    raise ApiError("Invalid Xiaomi redirect")


async def follow(session, url):
    """Keep every Set-Cookie, including those on intermediate redirects."""
    cookies = {}
    for _ in range(8):
        target = trusted_url(url)
        response, _ = await request(session, "GET", target, headers=UA)
        cookies.update({k: m.value for k, m in response.cookies.items() if m.value})
        if not 300 <= response.status < 400:
            return cookies
        location = response.headers.get("Location")
        if not location:
            break
        url = target.join(URL(location, encoded=True))
    raise ApiError("Incomplete redirect chain")


class Passport:
    """Short-lived, isolated cookie jar for one configuration flow."""

    def __init__(self, session):
        self.session = session

    async def _call(self, path, params=None, data=None, cookies=None):
        return await request(
            self.session,
            "POST" if data else "GET",
            ACCOUNT + path,
            headers=UA,
            params=params,
            data=data,
            cookies=cookies,
        )

    async def start_qr(self) -> str:
        """Return just the phone-facing link, not the private polling URL."""
        _, text = await self._call(
            "/pass/serviceLogin", {"sid": SID, "_json": "true", "_locale": "zh_CN"}
        )
        seed = decode(text)
        params = {}
        if location := seed.get("location"):
            params.update(trusted_url(location).query)
        for key in ("_sign", "qs", "callback"):
            if isinstance(seed.get(key), str):
                params.setdefault(key, seed[key])
        if not params.get("_sign") or not params.get("callback"):
            raise ApiError("Missing QR challenge")
        _, text = await self._call(
            "/longPolling/loginUrl",
            {
                **params,
                "sid": SID,
                "_locale": "zh_CN",
                "_hasLogo": "false",
                "_qrsize": "240",
                "_dc": str(time.time_ns() // 1_000_000),
            },
        )
        challenge = decode(text)
        if str(challenge.get("code", 0)) != "0":
            raise AuthError
        login = trusted_url(challenge.get("loginUrl"))
        self._poll_url = trusted_url(challenge.get("lp"))
        return str(login)

    async def wait_qr(self):
        """Wait for explicit phone approval of this one-time challenge."""
        _, text = await request(
            self.session, "GET", self._poll_url, headers=UA, timeout=120
        )
        auth = decode(text)
        if str(auth.get("code", 0)) != "0" or auth.get("notificationUrl"):
            raise AuthError
        return await self._finish(auth)

    async def _captcha_image(self, auth):
        url = auth.get("captchaUrl")
        if not isinstance(url, str):
            return None
        target = trusted_url(url)
        try:
            async with self.session.get(
                target,
                headers=UA,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as response:
                content_type = response.headers.get("Content-Type", "")
                if response.status != 200 or "image/" not in content_type:
                    raise ApiError("Invalid Xiaomi captcha response")
                cookies = {k: m.value for k, m in response.cookies.items() if m.value}
                image = await response.read()
        except ApiError:
            raise
        except Exception:
            raise ApiError("Could not load Xiaomi captcha") from None
        if not image or len(image) > 1024 * 1024:
            raise ApiError("Invalid Xiaomi captcha image")
        self._captcha_ick = cookies.get("ick", "")
        mime = content_type.split(";", 1)[0]
        return f"data:{mime};base64," + base64.b64encode(image).decode("ascii")

    async def start(self, username, password, captcha=""):
        _, text = await self._call("/pass/serviceLogin", {"sid": SID, "_json": "true"})
        seed = decode(text)
        if not all(isinstance(seed.get(k), str) for k in ("qs", "_sign", "callback")):
            raise ApiError("Unexpected login challenge")
        _, text = await self._call(
            "/pass/serviceLoginAuth2",
            data={
                "_json": "true",
                "qs": seed["qs"],
                "_sign": seed["_sign"],
                "callback": seed["callback"],
                "sid": SID,
                "user": username,
                "hash": hashlib.md5(password.encode()).hexdigest().upper(),
                **({"captCode": captcha} if captcha else {}),
            },
            params={"_json": "true"},
            cookies={"ick": getattr(self, "_captcha_ick", "")} if captcha else None,
        )
        auth = decode(text)
        if str(auth.get("code")) != "0":
            if auth.get("captchaUrl"):
                image = await self._captcha_image(auth)
                raise CaptchaRequired(image)
            raise AuthError
        if not (notify := auth.get("notificationUrl")):
            return await self._finish(auth)
        url = trusted_url(notify)
        await follow(self.session, url)
        self.params = {
            "sid": SID,
            "context": url.query.get("context", ""),
            "_locale": "zh_CN",
        }
        await self._call("/identity/list", {**self.params, "supportedMask": "0"})
        await self._call("/identity/auth/verifyPhone", {"_flag": "4", "_json": "true"})
        _, text = await self._call(
            "/identity/auth/sendPhoneTicket",
            self.params,
            {"retry": "0", "icode": "", "_json": "true"},
        )
        if str(decode(text).get("code")) != "0":
            raise AuthError
        return None

    async def verify(self, code):
        response, text = await self._call(
            "/identity/auth/verifyPhone",
            {**self.params, "_flag": "8", "_json": "true", "mask": "0"},
            {
                "_flag": "8",
                "ticket": code,
                "trust": "false",
                "_json": "true",
                "ick": "",
            },
        )
        auth = (
            {"location": response.headers["Location"]}
            if "Location" in response.headers
            else decode(text)
        )
        if not (auth.get("location") or auth.get("passToken")):
            raise AuthError
        return await self._finish(auth)

    async def _finish(self, auth):
        if (location := auth.get("location")) and not (
            auth.get("passToken") and auth.get("userId")
        ):
            await follow(self.session, location)
        cookies = {m.key: m.value for m in self.session.cookie_jar}
        result = {
            key: str(auth.get(key) or cookies.get(key) or "")
            for key in ("passToken", "userId", "cUserId")
        }
        if not result["passToken"] or not result["userId"]:
            raise AuthError
        return result


class CloudClient:
    def __init__(self, session, config, *, gps=False):
        self.session = session
        self.config = config
        self.mobile = config["device_id"]
        self.gps = gps
        self.cookies = {}

    async def _refresh(self):
        self.session.cookie_jar.clear()
        _, text = await request(
            self.session,
            "GET",
            ACCOUNT + "/pass/serviceLogin",
            headers=UA,
            params={
                "_json": "true",
                "appName": "com.mi.car.mobile",
                "sid": SID,
                "_locale": "zh_CN",
            },
            cookies={
                "passToken": self.config["passToken"],
                "userId": self.config["userId"],
                "deviceId": self.mobile,
            },
        )
        auth = decode(text)
        if str(auth.get("code")) != "0":
            raise AuthError
        if not all(auth.get(k) for k in ("nonce", "ssecurity", "location")):
            raise ApiError("Unexpected token response")
        challenge = f"nonce={auth['nonce']}&{auth['ssecurity']}"
        sign = base64.b64encode(hashlib.sha1(challenge.encode()).digest()).decode()
        # Preserve the original encoded query in the callback URL.
        loc = trusted_url(auth["location"])
        cookies = await follow(self.session, loc.extend_query(clientSign=sign))
        self.session.cookie_jar.clear()
        token = cookies.get(SID + "_serviceToken") or cookies.get("serviceToken")
        if not token:
            raise AuthError
        self.cookies = {"serviceToken": token, "mobileId": self.mobile}
        for key in ("cUserId", SID + "_ph", SID + "_slh"):
            if value := cookies.get(key) or self.config.get(key):
                self.cookies[key] = value

    async def _post(self, path, body, *, write=False):
        if not self.cookies:
            await self._refresh()
        for attempt in range(2):
            try:
                response, text = await request(
                    self.session,
                    "POST",
                    API + path,
                    json=body,
                    headers={**HEADERS, "request-source": "app"},
                    cookies=self.cookies,
                )
                if response.status != 200:
                    raise ApiError("Unexpected EV status")
                result = decode(text)
                if "code" in result:
                    check_code(result, ("0", "200"))
                elif write and result.get("success") is not True:
                    raise ApiError("Missing command acknowledgement")
                if result.get("success") is False or (
                    write and result.get("data") is False
                ):
                    raise ApiError("EV request failed")
                return result.get("data")
            except AuthError:
                if attempt or write:
                    self.cookies.clear()
                    raise
                await self._refresh()

    async def vehicles(self):
        data = await self._post(
            "clientbusiness/IcccUserAuthService/getUserCarListV3",
            {
                **DEVICE,
                "viewList": ["SIDE_VIEW_DARK", "TOP_VIEW_DARK", "OBLIQUE_VIEW_HALF"],
            },
        )
        if not isinstance(data, dict):
            raise ApiError("Invalid vehicle list")
        rows = []
        for key in ("ownCarList", "authorizedCarList"):
            if isinstance(data.get(key), list):
                rows.extend(data[key])
        return vehicle_list(rows, "vid")

    async def status(self, vid):
        fields = IIDS | GPS if self.gps else IIDS
        data = await self._post(
            CONTROL + "subscriptions",
            {
                **HEADERS,
                "ignoreSessionDurationLimit": False,
                "iids": list(fields.values()),
                "mobileId": self.mobile,
                "subId": self.mobile + "carControl",
                "topics": ["naviReportRegular"],
                "vid": vid,
            },
        )
        if (
            not isinstance(data, dict)
            or str(data.get("vid", vid)) != vid
            or not isinstance(data.get("properties"), list)
        ):
            raise ApiError("Invalid EV status")
        result = cloud_status(data["properties"], self.gps)
        if result.get("gear") == "P":
            try:
                parking = await self._post(
                    "datasync/widget/parking-spot/query", {**DEVICE, "vid": vid}
                )
            except ApiError:
                pass  # Optional endpoint; a missing spot must not mask other telemetry.
            else:
                if isinstance(parking, dict) and isinstance(
                    spot := parking.get("parkingSpotNumber"), str
                ):
                    result["parking"] = spot.strip()[:255] or None
        return result

    async def _read_fields(self, vid, keys):
        result = await self._post(
            CONTROL + "refreshResults",
            {
                **DEVICE,
                "mobileId": self.mobile,
                "vid": vid,
                "iids": [IIDS[key] for key in keys],
            },
        )
        items = result.get("iids") if isinstance(result, dict) else None
        if not isinstance(items, list) or str(result.get("vid", vid)) != vid:
            raise ApiError("Invalid readback")
        seen = set()
        for item in items:
            if not isinstance(item, dict) or str(item.get("vid", vid)) != vid:
                raise ApiError("Invalid readback vehicle")
            iid = item.get("iid")
            if not isinstance(iid, str) or iid in seen:
                raise ApiError("Ambiguous readback")
            seen.add(iid)
        return cloud_status(items, False)

    async def _write(self, vid, key, wire_value):
        body = {
            **DEVICE,
            "mobileId": self.mobile,
            "requestId": str(uuid4()) + "-mobile",
        }
        if key in ACTIONS:
            iid, param = ACTIONS[key]
            inputs = [{"name": param, "value": wire_value}] if param else []
            body.update({"vid": vid, "iid": iid, "in": inputs})
            channel = "actions"
        else:
            body["params"] = [{"vid": vid, "iid": IIDS[key], "value": wire_value}]
            channel = "properties"
        # Never repeat a write, including on an authentication failure.
        await self._post(CONTROL + channel, body, write=True)

    async def _confirm(self, vid, key, expected):
        keys = {"windows": WINDOWS, "remote_start": ("remote_start", "last_start")}.get(
            key, (key,)
        )
        delays = (3, 7, 12) if key == "trunk" else (2, 4, 6)
        for delay in delays:
            await asyncio.sleep(delay)
            snapshot = await self._read_fields(vid, keys)
            if snapshot[key] == expected:
                extra = {
                    "windows": ("windows", "window_open"),
                    "trunk": ("trunk_state",),
                }.get(key, ())
                return {field: snapshot[field] for field in (*keys, *extra)}
        raise ApiError("No readback confirmation")

    async def set_climate(self, vid, key, value):
        if key == "ac" and value in (0, 1):
            expected = bool(value)
        elif (
            key == "target_temp"
            and (temp := number(value)) is not None
            and 16 <= temp <= 32
            and (temp * 2).is_integer()
        ):
            expected = temp
        else:
            raise ValueError("Unsupported climate command")
        await self._write(vid, key, value)
        await self._confirm(vid, key, expected)

    async def control(self, vid, key, value):
        """Translate a limited set of normalized states, never arbitrary IIDs."""
        if key == "windows" and value in WINDOW_MODES:
            wire = WINDOW_MODES[value]
        elif key in ("flash", "horn", "remote_start") and value is True:
            wire = {"flash": 1, "horn": 3, "remote_start": None}[key]
        elif key in (
            "unlocked",
            "trunk",
            "defrost",
            "max_cooling",
            "max_heating",
        ) and isinstance(value, bool):
            on, off = {"unlocked": (1, 2), "trunk": (6, 0), "defrost": (2, 0)}.get(
                key, (1, 0)
            )
            wire = on if value else off
        else:
            raise ValueError("Unsupported vehicle command")

        # A cached HA state is not a sufficient precondition for a vehicle command.
        keys = ["gear"]
        check_current = key in ("remote_start", "trunk", "unlocked")
        if check_current:
            keys.append(key)
        before = await self._read_fields(vid, keys)
        if before["gear"] != "P":
            raise NotParked
        if check_current:
            if before[key] is None:
                raise ApiError("Unknown or transitional state")
            if before[key] == value:
                fields = ("trunk", "trunk_state") if key == "trunk" else (key,)
                return {field: before[field] for field in fields}
        await self._write(vid, key, wire)
        if key in ("flash", "horn"):
            return {}  # Momentary actions have no persistent state to confirm.
        return await self._confirm(vid, key, value)
