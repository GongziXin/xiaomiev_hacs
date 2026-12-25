"""Xiaomi account and EV app protocol, adapted from chhc007/micar_homeassistant."""

import asyncio
import base64
import hashlib
import secrets
import string
from uuid import uuid4

from yarl import URL

from .api import ApiError, AuthError, check_code, decode, request, vehicle_list
from .const import GPS, IIDS
from .data import cloud_status, number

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

    async def _call(self, path, params=None, data=None):
        return await request(
            self.session,
            "POST" if data else "GET",
            ACCOUNT + path,
            headers=UA,
            params=params,
            data=data,
        )

    async def start(self, username, password):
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
            },
        )
        auth = decode(text)
        if str(auth.get("code")) != "0":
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
                if result.get("success") is False:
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
        if not isinstance(data, dict) or not isinstance(data.get("properties"), list):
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

    async def set_climate(self, vid, key, value):
        if key not in ("ac", "target_temp"):
            raise ValueError("Unsupported command")
        iid = IIDS[key]
        await self._post(
            CONTROL + "properties",
            {
                **DEVICE,
                "mobileId": self.mobile,
                "params": [{"vid": vid, "iid": iid, "value": value}],
                "requestId": str(uuid4()) + "-mobile",
            },
            write=True,
        )
        for delay in (2, 4, 6):
            await asyncio.sleep(delay)
            result = await self._post(
                CONTROL + "refreshResults",
                {**DEVICE, "mobileId": self.mobile, "vid": vid, "iids": [iid]},
            )
            items = result.get("iids") if isinstance(result, dict) else None
            if isinstance(items, list) and any(
                isinstance(item, dict)
                and item.get("iid") == iid
                and number(item.get("value")) == value
                for item in items
            ):
                return
        raise ApiError("No readback confirmation")
