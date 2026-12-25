"""Synthetic, deterministic responses. No live accounts or network access."""

import json
from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from custom_components.xiaomiev.api import ApiError, AuthError, MateClient, base_url
from custom_components.xiaomiev.cloud import (
    SID,
    CaptchaRequired,
    CloudClient,
    Passport,
    trusted_url,
)
from custom_components.xiaomiev.const import GPS
from custom_components.xiaomiev.data import cloud_status, mate_status

AUTH = {"userId": "42", "passToken": "example", "cUserId": "user"}
CONFIG = {**AUTH, "device_id": "test-device"}
QR_SEED = {
    "location": "https://account.xiaomi.com/pass/login?_sign=abc%2B123&callback=https%3A%2F%2Fmobile.iccc.xiaomiev.com%2Fcallback&qs=%3Fsid%3Diccc_app_api"
}
QR = {
    "loginUrl": "https://account.xiaomi.com/qr?ticket=example",
    "lp": "https://account.xiaomi.com/longPolling/wait?ticket=private%2Bexample",
}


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
async def test_qr_login():
    client = session(
        reply(QR_SEED),
        reply({"code": 0, **QR}),
        reply("&&&START&&&" + json.dumps({"code": 0, **AUTH, "extra": "ignored"})),
    )
    passport = Passport(client)
    assert await passport.start_qr() == QR["loginUrl"]
    call = client.request.call_args
    assert call.args[1] == "https://account.xiaomi.com/longPolling/loginUrl"
    assert call.kwargs["params"]["sid"] == SID
    assert call.kwargs["params"]["_sign"] == "abc+123"
    assert await passport.wait_qr() == AUTH
    call = client.request.call_args
    assert str(call.args[1]) == QR["lp"]
    assert not call.kwargs["allow_redirects"]
    assert call.kwargs["timeout"].total == 120


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["loginUrl", "lp"])
async def test_qr_untrusted_link(field):
    client = session(reply(QR_SEED), reply({**QR, field: "https://example.test/qr"}))
    with pytest.raises(ApiError):
        await Passport(client).start_qr()
    assert client.request.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer", [{"code": 1, **AUTH}, {"code": 0}, {"notificationUrl": "verify", **AUTH}]
)
async def test_qr_incomplete_or_denied(answer):
    client = session(reply(QR_SEED), reply(QR), reply(answer))
    passport = Passport(client)
    await passport.start_qr()
    with pytest.raises(AuthError):
        await passport.wait_qr()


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


def readback(fields):
    return {"iids": [{"iid": k, "value": v} for k, v in fields.items()]}


def test_extended_telemetry():
    fields = {
        "13.6.1": 0,
        "7.1.4": 2,
        "7.7.13": 1,
        "7.7.12": 0,
        "13.11.4": 1,
        "13.11.5": 1798156800000,
        "2.8.3": 5,
        "5.1.1": 0,
    }
    status = cloud_status(readback(fields)["iids"], False)
    assert status["parked"] and status["defrost"] and status["remote_start"]
    assert status["max_cooling"] and status["max_heating"] is False
    assert status["trunk_state"] == "opening" and status["trunk"] is None
    assert status["last_start"].timestamp() == 1798156800
    assert status["windows"] is status["window_open"] is None
    for value, mode, opened in (
        (0, "closed", False),
        (20, "vent", True),
        (55, None, True),
        (99, "open", True),
    ):
        props = readback({f"5.{i}.1": value for i in range(1, 5)})
        status = cloud_status(props["iids"], False)
        assert status["windows"] == mode and status["window_open"] is opened
    invalid = cloud_status(
        readback({"7.1.4": 1, "13.11.5": 1e99, "13.6.1": -1})["iids"], False
    )
    assert invalid["defrost"] is invalid["last_start"] is invalid["parked"] is None
    mate = mate_status(
        {
            "observedAt": "2026-12-25 10:00:00",
            "remainingRange": 301,
            "dynamicRange": 260,
            "dcdRangeSocType": 5,
        }
    )
    assert mate["observed_at"].isoformat() == "2026-12-25T10:00:00+08:00"
    assert mate["display_range"] == 260
    assert (
        mate_status({"remainingRange": 301, "dcdRangeSocType": 5})["display_range"]
        == 301
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "target", "iid", "wire", "before", "after"),
    [
        ("trunk", True, "2.8.3", 6, 0, 6),
        ("trunk", False, "2.8.3", 0, 6, 0),
        ("unlocked", True, "2.1.3", 1, 2, 1),
        ("unlocked", False, "2.1.3", 2, 1, 2),
        ("max_cooling", True, "7.7.13", 1, 0, 1),
        ("max_heating", False, "7.7.12", 0, 1, 0),
    ],
)
async def test_properties_commands(key, target, iid, wire, before, after):
    api = CloudClient(session(), CONFIG)
    with (
        patch.object(
            api,
            "_post",
            side_effect=[
                readback({"13.6.1": 0, iid: before}),
                None,
                readback({iid: after}),
            ],
        ) as send,
        patch("custom_components.xiaomiev.cloud.asyncio.sleep", new_callable=AsyncMock),
    ):
        result = await api.control("1", key, target)
    assert result[key] is target
    write = send.call_args_list[1]
    assert write.args[0].endswith("/properties") and write.kwargs["write"]
    assert write.args[1]["params"] == [{"vid": "1", "iid": iid, "value": wire}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "target", "iid", "param", "wire", "after"),
    [
        (
            "remote_start",
            True,
            "13.11.3",
            None,
            None,
            {"13.11.4": 1, "13.11.5": 1798156800000},
        ),
        ("defrost", True, "13.10.1", "status", 2, {"7.1.4": 2}),
        (
            "windows",
            "vent",
            "5.5.1",
            "position",
            1,
            {f"5.{i}.1": 10 for i in range(1, 5)},
        ),
        ("flash", True, "13.1.1", "workMode", 1, {}),
        ("horn", True, "13.1.1", "workMode", 3, {}),
    ],
)
async def test_action_commands(key, target, iid, param, wire, after):
    api = CloudClient(session(), CONFIG)
    with (
        patch.object(
            api,
            "_post",
            side_effect=[readback({"13.6.1": 0, "13.11.4": 0}), None, readback(after)],
        ) as send,
        patch("custom_components.xiaomiev.cloud.asyncio.sleep", new_callable=AsyncMock),
    ):
        result = await api.control("1", key, target)
    if after:
        assert result[key] == target
    else:
        assert result == {} and send.await_count == 2
    write = send.call_args_list[1]
    assert write.args[0].endswith("/actions") and write.kwargs["write"]
    body = write.args[1]
    assert body["vid"] == "1" and body["iid"] == iid
    assert body["in"] == ([{"name": param, "value": wire}] if param else [])


@pytest.mark.asyncio
async def test_preflight_and_no_duplicate_writes():
    api = CloudClient(session(), CONFIG)
    for props in ({}, {"13.6.1": 3, "2.8.3": 0}, {"13.6.1": 0, "2.8.3": 5}):
        with (
            patch.object(api, "_post", return_value=readback(props)) as send,
            pytest.raises(ApiError),
        ):
            await api.control("1", "trunk", True)
        assert send.await_count == 1 and not send.call_args.kwargs.get("write")
    with patch.object(
        api, "_post", return_value=readback({"13.6.1": 0, "2.1.3": 2})
    ) as send:
        assert await api.control("1", "unlocked", False) == {"unlocked": False}
        assert send.await_count == 1
    with (
        patch.object(
            api,
            "_post",
            side_effect=[
                readback({"13.6.1": 0}),
                None,
                *[readback({"5.1.1": 100})] * 3,
            ],
        ) as send,
        patch("custom_components.xiaomiev.cloud.asyncio.sleep", new_callable=AsyncMock),
        pytest.raises(ApiError),
    ):
        await api.control("1", "windows", "open")
    assert sum(c.kwargs.get("write", False) for c in send.call_args_list) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        {"vid": "other", **readback({"13.6.1": 0})},
        {"iids": [{"vid": "other", "iid": "13.6.1", "value": 0}]},
        {"iids": [{"iid": "13.6.1", "value": 3}, {"iid": "13.6.1", "value": 0}]},
    ],
)
async def test_ambiguous_preflight_never_writes(response):
    api = CloudClient(session(), CONFIG)
    with (
        patch.object(api, "_post", return_value=response) as send,
        pytest.raises(ApiError),
    ):
        await api.control("1", "horn", True)
    assert send.await_count == 1 and not send.call_args.kwargs.get("write")


@pytest.mark.asyncio
async def test_mate_write_and_history_transport():
    transport = session(
        reply({"code": 200, "data": {"list": []}}),
        reply({"code": 403}),
        reply({"code": 200, "data": {"vehicleId": 2, "charging": True}}),
    )
    api = MateClient(transport, {"url": "https://example.test", "api_key": "example"})
    assert (await api.history("1", "trips", filters={"pageSize": 1}))["list"] == []
    assert transport.request.call_args.args == (
        "POST",
        "https://example.test/api/openapi/v1/vehicles/1/trips",
    )
    with pytest.raises(AuthError):
        await api.set_charging_cost("1", 1.99, False)
    assert transport.request.call_count == 2
    with pytest.raises(ApiError):
        await api.detect_charging("1")


@pytest.mark.asyncio
async def test_passport_password_captcha_submission():
    image_response = MagicMock()
    image_response.status = 200
    image_response.headers = {"Content-Type": "image/png"}
    image_response.cookies = {"ick": SimpleNamespace(value="captcha-cookie")}
    image_response.read = AsyncMock(return_value=b"png-image")
    image_response.__aenter__ = AsyncMock(return_value=image_response)
    image_response.__aexit__ = AsyncMock(return_value=None)
    client = session(
        reply({"qs": "q", "_sign": "s", "callback": "c"}),
        reply({"code": 87001, "captchaUrl": "https://account.xiaomi.com/captcha"}),
        reply({"qs": "q", "_sign": "s", "callback": "c"}),
        reply({"code": 0, **AUTH}),
    )
    client.get = MagicMock(return_value=image_response)
    passport = Passport(client)
    with pytest.raises(CaptchaRequired) as err:
        await passport.start("user", "password")
    assert err.value.image.startswith("data:image/png;base64,")
    result = await passport.start("user", "password", captcha="AB12")
    assert result == AUTH
    call = client.request.call_args_list[-1]
    assert call.kwargs["data"]["captCode"] == "AB12"
    assert call.kwargs["cookies"] == {"ick": "captcha-cookie"}
