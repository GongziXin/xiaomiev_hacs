"""Normalize the two different wire formats without carrying over stale values."""

import contextlib
import math
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from .const import GPS, IIDS, MATE_FIELDS, TRUNK_STATES, TYRES, WINDOWS

MATE_TIME = "%Y-%m-%d %H:%M:%S"
SHANGHAI = timezone(timedelta(hours=8))


def number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except TypeError, ValueError, OverflowError:
        return None
    return parsed if math.isfinite(parsed) else None


def normalize(fields: dict) -> dict:
    result = {key: number(raw) for key, raw in fields.items()}
    for key, value in result.items():
        if value is None:
            continue
        if (key == "battery" or key.startswith("window_")) and not 0 <= value <= 100:
            result[key] = None
        if key in ("range", "dynamic_range", "odometer") and value < 0:
            result[key] = None
    if "parking" in fields:
        spot = fields["parking"]
        result["parking"] = (
            spot.strip()[:255] or None if isinstance(spot, str) else None
        )
    return result


def mate_status(payload: dict) -> dict:
    result = normalize({key: payload.get(field) for key, field in MATE_FIELDS.items()})
    for key in ("charging", "sentry"):
        raw = payload.get(MATE_FIELDS[key])
        result[key] = raw if isinstance(raw, bool) else None
    result["display_range"] = (
        result["dynamic_range"]
        if number(payload.get("dcdRangeSocType")) == 5
        and result["dynamic_range"] is not None
        else result["range"]
    )
    if isinstance(observed := payload.get("observedAt"), str):
        with contextlib.suppress(ValueError):
            result["observed_at"] = datetime.strptime(observed, MATE_TIME).replace(
                tzinfo=SHANGHAI
            )
    return result


def window_mode(positions: list) -> str | None:
    # Do not label a small gap as closed, even when it is within the app's tolerance.
    if None not in positions:
        for mode, low, high in (("closed", 0, 0), ("vent", 3, 45), ("open", 95, 100)):
            if all(low <= position <= high for position in positions):
                return mode
    return None


def cloud_status(properties: list, gps: bool) -> dict:
    raw = {
        p.get("iid"): p.get("value")
        for p in properties
        if isinstance(p, dict) and isinstance(p.get("iid"), str)
    }
    fields = IIDS | GPS if gps else IIDS
    result = normalize({key: raw.get(iid) for key, iid in fields.items()})
    unit = result.pop("pressure_unit")
    for key in TYRES:
        if (pressure := result[key]) is not None:
            # In kPa mode the app API sends pascals, not kilopascals.
            divisor = {0: 100000, 1: 1, 2: 14.5038}.get(unit, 1)
            bar = pressure / divisor
            result[key] = round(bar, 2) if 0 <= bar <= 10 else None
    result["gear"] = {0: "P", 1: "R", 2: "N", 3: "D"}.get(result["gear"])
    result["parked"] = result["gear"] == "P" if result["gear"] else None
    positions = [result[key] for key in WINDOWS]
    result["windows"] = window_mode(positions)
    result["window_open"] = (
        True if any(positions) else (None if None in positions else False)
    )
    result["unlocked"] = {1: True, 2: False}.get(result["unlocked"])
    for key in ("ac", "max_cooling", "max_heating", "remote_start"):
        result[key] = {1: True, 0: False}.get(result[key])
    result["defrost"] = {2: True, 0: False}.get(result["defrost"])
    result["trunk_state"] = dict(enumerate(TRUNK_STATES)).get(result["trunk"])
    result["trunk"] = {0: False, 6: True}.get(result["trunk"])
    ms = result["last_start"]
    result["last_start"] = (
        datetime.fromtimestamp(ms / 1000, UTC)
        if ms is not None and 1e12 <= ms < 1e13
        else None
    )
    if gps:
        lat, lng = result.pop("latitude"), result.pop("longitude")
        coord = result.pop("coordinate_type")
        if (
            lat is not None
            and lng is not None
            and -90 <= lat <= 90
            and -180 <= lng <= 180
            and (lat or lng)
        ):
            result["location"] = _gcj02_to_wgs84(lat, lng) if coord == 2 else (lat, lng)
    return result


# Adapted from micar_homeassistant/device_tracker.py (MIT, chhc007).
_AXIS = 6378245.0
_OFFSET = 0.00669342162296594323


def _out_of_china(lat: float, lng: float) -> bool:
    """Skip conversion outside the applicable geographic bounds."""
    return not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _transform_lat(x: float, y: float) -> float:
    ret = (
        -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    )
    ret += (
        (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi))
        * 2.0
        / 3.0
    )
    ret += (
        (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    )
    ret += (
        (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0))
        * 2.0
        / 3.0
    )
    return ret


def _transform_lng(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (
        (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi))
        * 2.0
        / 3.0
    )
    ret += (
        (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    )
    ret += (
        (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi))
        * 2.0
        / 3.0
    )
    return ret


def _gcj02_to_wgs84(lat: float, lng: float) -> tuple[float, float]:
    """Approximate GCJ-02 to WGS-84 conversion."""
    if _out_of_china(lat, lng):
        return lat, lng
    d_lat = _transform_lat(lng - 105.0, lat - 35.0)
    d_lng = _transform_lng(lng - 105.0, lat - 35.0)
    rad_lat = lat / 180.0 * math.pi
    magic = math.sin(rad_lat)
    magic = 1.0 - _OFFSET * magic * magic
    sqrt_magic = math.sqrt(magic)
    d_lat = (d_lat * 180.0) / (
        (_AXIS * (1.0 - _OFFSET)) / (magic * sqrt_magic) * math.pi
    )
    d_lng = (d_lng * 180.0) / (_AXIS / sqrt_magic * math.cos(rad_lat) * math.pi)
    return lat - d_lat, lng - d_lng
