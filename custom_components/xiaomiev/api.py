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


async def request(session, method, url, **kwargs):
    try:
        async with session.request(
            method,
            url,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=20),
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
        self.url = base_url(config["url"]) + "/api/openapi/v1/vehicles"
        self.key = config["api_key"]

    async def _get(self, path=""):
        response, text = await request(
            self.session,
            "GET",
            self.url + path,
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
        rows = await self._get()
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
        data = await self._get("/status/" + vid)
        if not isinstance(data, dict) or str(data.get("vehicleId")) != vid:
            raise ApiError("Invalid vehicle status")
        return mate_status(data)
