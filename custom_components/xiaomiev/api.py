"""HTTP boundary and Xiaomi EV Mate Open API v1."""

import json
from dataclasses import dataclass

import aiohttp
from yarl import URL

from .data import mate_status


class ApiError(Exception):
    """Transport or invalid response. Never include credentials or response text."""


class AuthError(ApiError):
    """Authentication or scope rejected."""


@dataclass(frozen=True)
class Vehicle:
    id: str
    name: str
    model: str


def vehicle_list(rows: list, id_key: str) -> dict[str, Vehicle]:
    vehicles = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get(id_key):
            continue
        vid = str(row[id_key])
        model = str(row.get("carModel") or "Xiaomi EV")
        name = str(row.get("carName") or model)
        vehicles[vid] = Vehicle(vid, name, model)
    return vehicles


def decode(text: str) -> dict:
    try:
        value = json.loads(text.removeprefix("&&&START&&&"))
    except ValueError:
        raise ApiError("Invalid JSON") from None
    if not isinstance(value, dict):
        raise ApiError("Unexpected JSON")
    return value


async def request(session, method, url, *, timeout=20, **kwargs):
    try:
        async with session.request(
            method,
            url,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=timeout),
            **kwargs,
        ) as response:
            if response.status in (401, 403):
                raise AuthError
            if response.status >= 400:
                raise ApiError(f"HTTP {response.status}")
            return response, await response.text(errors="replace")
    except aiohttp.ClientError, TimeoutError, ValueError:
        raise ApiError("Connection failed") from None


def check_code(payload: dict, success: tuple[str, ...]):
    code = str(payload.get("code"))
    if code in ("401", "403"):
        raise AuthError
    if code not in success:
        raise ApiError("API rejected request")


def base_url(raw: str) -> str:
    url = URL(raw.strip())
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.user is not None
        or url.query_string
        or url.fragment
    ):
        raise ValueError
    return str(url).rstrip("/")


class MateClient:
    def __init__(self, session, config):
        self.session = session
        self.url = base_url(config["url"]) + "/api/openapi/v1"
        self.key = config["api_key"]

    async def _request(self, path, body=None, *, timeout=20):
        response, text = await request(
            self.session,
            "GET" if body is None else "POST",
            self.url + path,
            timeout=timeout,
            json=body,
            headers={
                "Authorization": f"Bearer {self.key}",
                "Accept": "application/json",
            },
        )
        if response.status != 200:
            raise ApiError("Unexpected HTTP status")
        payload = decode(text)
        check_code(payload, ("200",))
        return payload.get("data")

    async def vehicles(self):
        rows = await self._request("/vehicles")
        if not isinstance(rows, list):
            raise ApiError("Invalid vehicle list")
        return vehicle_list(
            [
                r
                for r in rows
                if isinstance(r, dict)
                and str(r.get("id")).isascii()
                and str(r.get("id")).isdigit()
            ],
            "id",
        )

    async def status(self, vid):
        data = await self._request("/vehicles/status/" + vid)
        if not isinstance(data, dict) or str(data.get("vehicleId")) != vid:
            raise ApiError("Invalid vehicle status")
        return mate_status(data)

    async def detect_charging(self, vid):
        data = await self._request(f"/charging/detect/{vid}")
        if (
            not isinstance(data, dict)
            or str(data.get("vehicleId")) != vid
            or not isinstance(data.get("charging"), bool)
        ):
            raise ApiError("Invalid charging status")
        return {
            key: data.get(key)
            for key in ("charging", "chargeStateDescription", "detectedAt")
        }

    async def history(self, vid, resource, *, record_id=None, filters=None):
        if resource not in ("trips", "charge-records"):
            raise ValueError("Unknown resource")
        path = f"/vehicles/{vid}/{resource}"
        if record_id is not None:
            if not str(record_id).isascii() or not str(record_id).isdigit():
                raise ValueError("Invalid record ID")
            path += f"/{record_id}"
        data = await self._request(path, filters)
        if not isinstance(data, dict) or str(data.get("vehicleId", vid)) != vid:
            raise ApiError("Invalid record data")
        if record_id is None and not isinstance(data.get("list"), list):
            raise ApiError("Invalid record list")
        return data

    async def set_charging_cost(self, vid, amount, points):
        await self._request(
            f"/charging/cost/{vid}", {"costAmount": amount, "pointsDeducted": points}
        )

    async def ask(self, vid, content, conversation_id):
        body = {"carId": int(vid), "content": content, "stream": False}
        if conversation_id:
            body["conversationId"] = conversation_id
        data = await self._request("/assistant/completions", body, timeout=200)
        if not isinstance(data, dict) or not isinstance(data.get("content"), str):
            raise ApiError("Invalid assistant response")
        return {
            key: data.get(key) for key in ("content", "conversationId", "messageId")
        }
