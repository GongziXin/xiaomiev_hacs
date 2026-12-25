"""Synthetic, deterministic responses. No live accounts or network access."""

import json
from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from custom_components.xiaomiev.api import ApiError, AuthError, MateClient, base_url
from custom_components.xiaomiev.cloud import SID, CloudClient, Passport, trusted_url
from custom_components.xiaomiev.const import GPS
from custom_components.xiaomiev.data import cloud_status, mate_status

AUTH = {"userId": "42", "passToken": "example", "cUserId": "user"}
CONFIG = {**AUTH, "device_id": "test-device"}


def reply(data, *, status=200, cookies=None, location=None):
    body = data if isinstance(data, str) else json.dumps(data)
    response = SimpleNamespace(
        text=AsyncMock(return_value=body),
        status=status,
        cookies=SimpleCookie(cookies or {}),
        headers={"Location": location} if location else {},
    )
    cm = MagicMock()
    cm.__aenter__.return_value = response
    return cm


def session(*responses):
    client = MagicMock()
    client.request.side_effect = responses
    return client


@pytest.mark.asyncio
async def test_no_sms_login():
    client = session(
        reply(
            "&&&START&&&" + json.dumps({"qs": "", "_sign": "test", "callback": "test"})
        ),
        reply({"code": 0, **AUTH}),
    )
    assert await Passport(client).start("username", "not-real") == AUTH
    assert "not-real" not in str(client.request.call_args_list)


@pytest.mark.asyncio
async def test_sms_login():
    client = session(
        reply({"qs": "", "_sign": "test", "callback": "test"}),
        reply(
            {
                "code": 0,
                "notificationUrl": "https://account.xiaomi.com/identity?context=abc",
            }
        ),
        reply("html"),
        reply({}),
        reply({}),
        reply({"code": 0}),
        reply({"code": 1}),
        reply({"location": "https://account.xiaomi.com/finish"}),
        reply("ok"),
    )
    client.cookie_jar = SimpleCookie(AUTH).values()
    login = Passport(client)
    assert await login.start("user", "private") is None
    with pytest.raises(AuthError):
        await login.verify("123")
    assert await login.verify("012345") == AUTH


@pytest.mark.asyncio
async def test_refresh_and_read():
    client = session(
        reply("", status=401),
        reply(
            {
                "code": 0,
                "nonce": 123,
                "ssecurity": "example",
                "location": "https://mobile.iccc.xiaomiev.com/callback?t=1%2B2",
            }
        ),
        reply(
            "",
            status=302,
            location="/done",
            cookies={SID + "_ph": "a", SID + "_slh": "b"},
        ),
        reply("", cookies={SID + "_serviceToken": "token"}),
        reply(
            {
                "code": 0,
                "data": {
                    "properties": [
                        {"iid": "4.4.1", "value": 0},
                        {"iid": "13.6.1", "value": "0"},
                    ]
                },
            }
        ),
        reply("", status=503),
    )
    api = CloudClient(client, CONFIG)
    api.cookies = {"serviceToken": "expired"}
    result = await api.status("1")
    assert result["battery"] == 0 and result["gear"] == "P"
    assert api.cookies == {
        "serviceToken": "token",
        "mobileId": "test-device",
        "cUserId": "user",
        SID + "_ph": "a",
        SID + "_slh": "b",
    }
    calls = client.request.call_args_list
    assert calls[1].kwargs["cookies"]["userId"] == "42"
    assert "t=1%2B2&clientSign=" in str(calls[2].args[1])
    assert not set(GPS.values()).intersection(calls[4].kwargs["json"]["iids"])
    assert all(not c.kwargs["allow_redirects"] for c in calls)


@pytest.mark.asyncio
async def test_empty_and_shared_vehicle_lists():
    api = CloudClient(session(), CONFIG)
    with patch.object(
        api,
        "_post",
        return_value={
            "ownCarList": None,
            "authorizedCarList": [{"vid": "A", "carModel": "YU7"}],
            "deliveryingCarList": [{"vid": "B"}],
        },
    ):
        assert list(await api.vehicles()) == ["A"]


@pytest.mark.asyncio
async def test_no_write_retry_on_failure():
    client = session(reply("rejected", status=401))
    api = CloudClient(client, CONFIG)
    api.cookies = {"serviceToken": "old"}
    with pytest.raises(AuthError):
        await api.set_climate("1", "ac", 1)
    assert client.request.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("match", [True, False])
async def test_readback(match):
    api = CloudClient(session(), CONFIG)
    data = {"iids": [{"iid": "7.2.3", "value": "22.5" if match else 19}]}
    with (
        patch.object(api, "_post", side_effect=[None, data, data, data]) as send,
        patch("custom_components.xiaomiev.cloud.asyncio.sleep", new_callable=AsyncMock),
    ):
        if match:
            await api.set_climate("1", "target_temp", 22.5)
        else:
            with pytest.raises(ApiError):
                await api.set_climate("1", "target_temp", 22.5)
        assert sum(c.kwargs.get("write", False) for c in send.call_args_list) == 1


@pytest.mark.asyncio
async def test_mate_responses():
    client = session(
        reply({"code": 200, "data": [{"id": 1, "carName": "Test", "carModel": "SU7"}]}),
        reply(
            {
                "code": 200,
                "data": {"vehicleId": 1, "batteryLevel": 88, "charging": False},
            }
        ),
        reply({"code": 401, "msg": "private message"}),
        reply({"code": 200, "data": {"vehicleId": 2}}),
        reply("<html>"),
        reply("", status=429),
    )
    api = MateClient(
        client, {"url": "https://example.test/path/", "api_key": "example"}
    )
    assert (await api.vehicles())["1"].name == "Test"
    result = await api.status("1")
    assert result["battery"] == 88 and result["charging"] is False
    assert (
        client.request.call_args.args[1]
        == "https://example.test/path/api/openapi/v1/vehicles/status/1"
    )
    assert (
        client.request.call_args.kwargs["headers"]["Authorization"] == "Bearer example"
    )
    with pytest.raises(AuthError) as err:
        await api.status("1")
    assert "private" not in str(err.value)
    for _ in range(3):
        with pytest.raises(ApiError):
            await api.status("1")


@pytest.mark.asyncio
async def test_offline():
    client = MagicMock()
    client.request.side_effect = aiohttp.ClientError("sensitive URL")
    api = MateClient(client, {"url": "https://example.test", "api_key": "example"})
    with pytest.raises(ApiError) as err:
        await api.vehicles()
    assert "sensitive" not in str(err.value)


def test_url_policy():
    for url in [
        "http://account.xiaomi.com",
        "https://xiaomi.com.example.test",
        "https://other.test",
        "https://user@mi.com",
    ]:
        with pytest.raises(ApiError):
            trusted_url(url)
    for url in ["ftp://host", "https://user:pass@host", "https://host?k=v", "host"]:
        with pytest.raises(ValueError):
            base_url(url)


def test_status_fields():
    props = [
        {"iid": iid, "value": value}
        for iid, value in {
            "4.4.1": "NaN",
            "2.1.3": 2,
            "9.5.1": 0,
            "9.1.1": 270000,
            "13.1.9": 121.5,
            "13.1.10": 31.2,
            "13.1.8": 2,
            "5.1.1": 0,
        }.items()
    ]
    status = cloud_status(props, True)
    assert status["battery"] is None and status["window_fl"] == 0
    assert status["front_left"] == 2.7 and status["unlocked"] is False
    assert status["ac"] is None
    assert status["location"][1] == pytest.approx(121.4955, abs=0.001)
    assert "location" not in cloud_status(props, False)
    assert "location" not in cloud_status([], True)
    assert mate_status({"batteryLevel": 101, "charging": "false"})["charging"] is None
    assert mate_status({"batteryLevel": 101})["battery"] is None
