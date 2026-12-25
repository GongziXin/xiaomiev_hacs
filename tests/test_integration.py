"""Exercise the actual HA flow manager, registry and lifecycle without a car."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from homeassistant import bootstrap, data_entry_flow, loader
from homeassistant.components.brands import BrandsIntegrationView
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntries,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.helpers.translation import async_get_translations

from custom_components.xiaomiev.api import ApiError, AuthError, MateClient, Vehicle
from custom_components.xiaomiev.cloud import CloudClient, Passport
from custom_components.xiaomiev.const import DOMAIN

CARS = {"1": Vehicle("1", "Blue", "SU7"), "2": Vehicle("2", "Blue", "YU7")}
MATE_INPUT = {"url": "https://ev.example.test/", "api_key": "test-key"}


@pytest_asyncio.fixture
async def hass(tmp_path):
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parents[1] / "custom_components",
        target_is_directory=True,
    )
    instance = HomeAssistant(str(tmp_path))
    instance.config.skip_pip = True
    loader.async_setup(instance)
    instance.config_entries = ConfigEntries(instance, {})
    assert await bootstrap.async_load_base_functionality(instance)
    try:
        with patch(
            "homeassistant.helpers.aiohttp_client._async_get_or_create_resolver",
            return_value=None,
        ):
            yield instance
    finally:
        await instance.async_stop(force=True)


def form_field(result, name):
    if hasattr(data_entry_flow, "probatio"):
        from probatio import to_field_list
    else:
        from voluptuous_serialize import convert as to_field_list

    fields = to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    return next(item for item in fields if item["name"] == name)


def assert_secret_field(result, name):
    field = form_field(result, name)
    assert field["selector"]["text"]["type"] == "password"
    if hasattr(data_entry_flow, "probatio"):
        assert field["secret"] is True


async def start(hass, provider, data):
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] == "menu"
    result = await flow.async_configure(result["flow_id"], {"next_step_id": provider})
    assert result["step_id"] == provider
    assert_secret_field(result, "api_key" if provider == "mate" else "password")
    return await flow.async_configure(result["flow_id"], data)


@pytest.mark.asyncio
async def test_integration_branding(hass):
    """Serve the same local MI artwork for icons and logos in both themes."""
    view = BrandsIntegrationView(hass)
    brand = Path(hass.config.path("custom_components", DOMAIN, "brand"))
    for suffix in (".png", "@2x.png"):
        icon = (brand / f"icon{suffix}").read_bytes()
        for name in ("icon", "logo", "dark_icon", "dark_logo"):
            response = await view._serve_from_custom_integration(DOMAIN, name + suffix)
            assert response is not None
            assert response.body == icon


@pytest.mark.asyncio
async def test_mate(hass):
    manager = hass.config_entries
    with (
        patch.object(MateClient, "vehicles", return_value=CARS),
        patch.object(
            MateClient, "status", return_value={"battery": 83, "charging": False}
        ) as status,
    ):
        result = await start(hass, "mate", MATE_INPUT)
        assert result["step_id"] == "vehicle"
        result = await manager.flow.async_configure(result["flow_id"], {"vid": "2"})
        entry = result["result"]
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        registry = er.async_get(hass)
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, entry.unique_id + "_battery"
        )
        assert hass.states.get(entity_id).state == "83"
        assert len(hass.states.async_all("binary_sensor")) == 3
        assert not hass.states.async_all("climate")
        result = await start(hass, "mate", MATE_INPUT)
        result = await manager.flow.async_configure(result["flow_id"], {"vid": "2"})
        assert result["reason"] == "already_configured"
        with patch.object(MateClient, "vehicles", side_effect=AuthError):
            result = await start(hass, "mate", MATE_INPUT)
            assert result["errors"] == {"base": "invalid_auth"}
            manager.flow.async_abort(result["flow_id"])
        status.side_effect = AuthError
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state == "unavailable"
        reauth = next(
            f
            for f in manager.flow.async_progress()
            if f["context"]["source"] == SOURCE_REAUTH
        )
        status.side_effect = None
        result = await manager.flow.async_configure(
            reauth["flow_id"], {**MATE_INPUT, "api_key": "new"}
        )
        assert result["reason"] == "reauth_successful"
        await hass.async_block_till_done()
        assert entry.data["api_key"] == "new"
        assert entry.state is ConfigEntryState.LOADED
        await manager.async_unload(entry.entry_id)
        assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.asyncio
async def test_cloud(hass):
    manager = hass.config_entries
    auth = {"userId": "42", "cUserId": "opaque", "passToken": "test-token"}
    with (
        patch.object(Passport, "start", return_value=None),
        patch.object(Passport, "verify", return_value=auth),
        patch.object(CloudClient, "vehicles", return_value={"1": CARS["1"]}),
        patch.object(
            CloudClient,
            "status",
            return_value={
                "battery": 56,
                "ac": False,
                "inside_temp": 21,
                "target_temp": 23,
                "location": (31, 121),
            },
        ),
    ):
        result = await start(
            hass, "cloud", {"username": "owner", "password": "private"}
        )
        assert result["step_id"] == "sms"
        assert_secret_field(result, "code")
        result = await manager.flow.async_configure(
            result["flow_id"], {"code": "012345"}
        )
        entry = result["result"]
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert not {"password", "username", "code"} & entry.data.keys()
        assert not hass.states.async_all("climate")
        assert not hass.states.async_all("device_tracker")
        for enable in (True, False):
            options = await manager.options.async_init(entry.entry_id)
            result = await manager.options.async_configure(
                options["flow_id"], {"interval": 90, "gps": enable, "climate": enable}
            )
            assert result["type"] == "create_entry"
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.LOADED
            assert entry.runtime_data.update_interval.total_seconds() == 90
            if enable:
                assert (
                    hass.states.async_all("device_tracker")[0].attributes["latitude"]
                    == 31
                )
                ac = hass.states.async_all("climate")[0]
                assert ac.state == "off"
                assert ac.attributes["current_temperature"] == 21
                assert ac.attributes["temperature"] == 23
                with patch.object(
                    CloudClient, "set_climate", new_callable=AsyncMock
                ) as command:
                    await hass.services.async_call(
                        "climate", "turn_on", {"entity_id": ac.entity_id}, blocking=True
                    )
                    command.assert_awaited_once_with("1", "ac", 1)
                    assert hass.states.get(ac.entity_id).state == "heat_cool"
                    await hass.services.async_call(
                        "climate",
                        "set_temperature",
                        {"entity_id": ac.entity_id, "temperature": 22.5},
                        blocking=True,
                    )
                    command.assert_awaited_with("1", "target_temp", 22.5)
                    assert (
                        hass.states.get(ac.entity_id).attributes["temperature"] == 22.5
                    )
            else:
                assert all(
                    s.state == "unavailable" for s in hass.states.async_all("climate")
                )
                assert all(
                    s.state == "unavailable"
                    for s in hass.states.async_all("device_tracker")
                )
        await manager.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_qr_login_and_reauth(hass):
    flow = hass.config_entries.flow
    auth = {"userId": "42", "passToken": "example", "cUserId": "opaque"}
    url = "https://account.xiaomi.com/qr?ticket=example"
    with (
        patch.object(Passport, "start_qr", return_value=url),
        patch.object(Passport, "wait_qr", return_value=auth) as approve,
        patch.object(CloudClient, "vehicles", return_value=CARS),
        patch.object(CloudClient, "status", return_value={"battery": 80}),
    ):
        result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        fid = result["flow_id"]
        assert "qr" in result["menu_options"]
        result = await flow.async_configure(fid, {"next_step_id": "qr"})
        assert form_field(result, "qr_code")["selector"]["qr_code"]["data"] == url
        result = await flow.async_configure(fid, {"device_id": "!"})
        assert result["errors"] == {"device_id": "invalid_device"}
        result = await flow.async_configure(fid, {"device_id": "original-device"})
        assert result["step_id"] == "vehicle"
        result = await flow.async_configure(fid, {"vid": "2"})
        entry = result["result"]
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert entry.data == {
            **auth,
            "provider": "cloud",
            "device_id": "original-device",
            "vid": "2",
            "model": "YU7",
        }
        assert entry.unique_id == "cloud_2"
        for user, expected in [("43", "wrong_vehicle"), ("42", "reauth_successful")]:
            approve.return_value = {**auth, "userId": user, "passToken": "renewed"}
            result = await flow.async_init(
                DOMAIN,
                context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
                data=entry.data,
            )
            assert result["menu_options"] == ["qr", "cloud"]
            fid = result["flow_id"]
            await flow.async_configure(fid, {"next_step_id": "qr"})
            result = await flow.async_configure(fid, {})
            assert result["reason"] == expected
            await hass.async_block_till_done()
            assert entry.data["device_id"] == "original-device"
            assert entry.data["passToken"] == ("example" if user == "43" else "renewed")
        result = await flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
        )
        fid = result["flow_id"]
        await flow.async_configure(fid, {"next_step_id": "qr"})
        result = await flow.async_configure(fid, {"device_id": "replacement-device"})
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()
        assert entry.data["device_id"] == "replacement-device"
        assert entry.unique_id == "cloud_2"
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_qr_retry_refresh_and_abort(hass):
    flow = hass.config_entries.flow
    cancelled = []

    async def wait_for_phone():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)

    with (
        patch.object(
            Passport, "start_qr", side_effect=["first", "second", "third"]
        ) as start_qr,
        patch.object(Passport, "wait_qr", side_effect=AuthError) as approve,
    ):
        result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        fid = result["flow_id"]
        await flow.async_configure(fid, {"next_step_id": "qr"})
        await asyncio.sleep(0)
        approve.side_effect = wait_for_phone
        result = await flow.async_configure(fid, {})
        assert result["errors"] == {"base": "qr_failed"}
        assert form_field(result, "qr_code")["selector"]["qr_code"]["data"] == "second"
        result = await flow.async_configure(fid, {})
        assert result["errors"] == {"base": "qr_pending"}
        assert start_qr.await_count == 2
        result = await flow.async_configure(fid, {"refresh": True})
        assert form_field(result, "qr_code")["selector"]["qr_code"]["data"] == "third"
        await asyncio.sleep(0)
        assert len(cancelled) == 1
        flow.async_abort(fid)
        await asyncio.sleep(0)
        assert len(cancelled) == 2


@pytest.mark.asyncio
async def test_qr_unavailable(hass):
    flow = hass.config_entries.flow
    with patch.object(Passport, "start_qr", side_effect=ApiError):
        result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "qr"})
        assert result["reason"] == "qr_unavailable"


@pytest.mark.asyncio
async def test_discovery_translations(hass):
    assert DOMAIN in await loader.async_get_config_flows(hass)
    descriptions = await loader.async_get_integration_descriptions(hass)
    assert descriptions["custom"]["integration"][DOMAIN]["config_flow"]
    for language, label in [("zh-Hans", "电量"), ("en", "Battery")]:
        entities = await async_get_translations(hass, language, "entity", [DOMAIN])
        assert entities["component.xiaomiev.entity.sensor.battery.name"] == label
        forms = await async_get_translations(hass, language, "config", [DOMAIN])
        assert forms["component.xiaomiev.config.step.user.menu_options.mate"]
        assert forms["component.xiaomiev.config.step.user.menu_options.qr"]
        assert forms["component.xiaomiev.config.step.reauth.menu_options.qr"]


async def enable_options(hass, entry, **kwargs):
    manager = hass.config_entries.options
    options = await manager.async_init(entry.entry_id)
    result = await manager.async_configure(
        options["flow_id"], {"interval": 120, **kwargs}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


def entity_id(hass, entry, platform, key):
    result = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.unique_id}_{key}"
    )
    assert result
    return result


@pytest.mark.asyncio
async def test_control_platforms(hass):
    from homeassistant.exceptions import HomeAssistantError

    vehicle = {
        "gear": "P",
        "unlocked": False,
        "trunk": False,
        "trunk_state": "closed",
        "windows": "closed",
        "remote_start": False,
        "defrost": False,
    }
    with (
        patch.object(
            Passport, "start", return_value={"userId": "42", "passToken": "private"}
        ),
        patch.object(CloudClient, "vehicles", return_value={"1": CARS["1"]}),
        patch.object(CloudClient, "status", return_value=vehicle),
        patch.object(
            CloudClient, "control", side_effect=lambda vid, k, v: {k: v}
        ) as send,
    ):
        entry = (
            await start(hass, "cloud", {"username": "test", "password": "private"})
        )["result"]
        await hass.async_block_till_done()
        for platform in ("lock", "cover", "select", "switch"):
            assert not hass.states.async_all(platform)
        data = {"config_entry_id": entry.entry_id, "confirm": True}
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(DOMAIN, "remote_start", data, blocking=True)
        with pytest.raises(HomeAssistantError):
            await entry.runtime_data.control("unlocked", True)
        await enable_options(
            hass,
            entry,
            door_lock=True,
            power_trunk=True,
            climate_extras=True,
            windows=True,
            climate=True,
            locate=True,
            remote_start=True,
        )
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                DOMAIN, "remote_start", {**data, "confirm": False}, blocking=True
            )
        send.assert_not_awaited()
        await hass.services.async_call(DOMAIN, "remote_start", data, blocking=True)
        send.assert_awaited_once_with("1", "remote_start", True)
        for platform, key, action, command, value, state in [
            ("lock", "door_lock", "unlock", "unlocked", True, "unlocked"),
            ("lock", "door_lock", "lock", "unlocked", False, "locked"),
            ("cover", "power_trunk", "open_cover", "trunk", True, "open"),
            ("select", "windows", "select_option", "windows", "vent", "vent"),
            ("switch", "defrost", "turn_on", "defrost", True, "on"),
            ("button", "flash", "press", "flash", True, None),
        ]:
            eid = entity_id(hass, entry, platform, key)
            args = {"entity_id": eid}
            if platform == "select":
                args["option"] = value
            await hass.services.async_call(platform, action, args, blocking=True)
            send.assert_awaited_with("1", command, value)
            if state:
                assert hass.states.get(eid).state == state
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_refresh_recovery_and_diagnostics(hass):
    from custom_components.xiaomiev.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    with (
        patch.object(MateClient, "vehicles", return_value={"1": CARS["1"]}),
        patch.object(
            MateClient,
            "status",
            return_value={"battery": 42, "parking": "private-spot"},
        ) as status,
    ):
        entry = (await start(hass, "mate", MATE_INPUT))["result"]
        await hass.async_block_till_done()
        info = await async_get_config_entry_diagnostics(hass, entry)
        for private in (
            "private-spot",
            MATE_INPUT["api_key"],
            "example.test",
            entry.unique_id,
        ):
            assert private not in str(info)
        connected = entity_id(hass, entry, "binary_sensor", "connected")
        stamp = entity_id(hass, entry, "sensor", "last_update")
        refresh = entity_id(hass, entry, "button", "refresh")
        initial = hass.states.get(stamp).state
        initial_time = entry.runtime_data.data["last_update"]
        assert hass.states.get(connected).state == "on"
        status.side_effect = ApiError("Offline")
        await entry.runtime_data.async_refresh()
        assert hass.states.get(connected).state == "off"
        assert hass.states.get(stamp).state == initial
        status.side_effect = None
        await hass.services.async_call(
            "button", "press", {"entity_id": refresh}, blocking=True
        )
        assert hass.states.get(connected).state == "on"
        assert entry.runtime_data.data["last_update"] > initial_time
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_mate_actions(hass):
    from homeassistant.exceptions import HomeAssistantError

    async def run(action, **kwargs):
        return await hass.services.async_call(
            DOMAIN,
            action,
            {"config_entry_id": entry.entry_id, **kwargs},
            blocking=True,
            return_response=action != "set_charging_cost",
        )

    with (
        patch.object(MateClient, "vehicles", return_value={"1": CARS["1"]}),
        patch.object(MateClient, "status", return_value={"battery": 42}),
        patch.object(MateClient, "_request") as request,
    ):
        entry = (await start(hass, "mate", MATE_INPUT))["result"]
        await hass.async_block_till_done()
        actions = (await async_get_all_descriptions(hass))[DOMAIN]
        assert len(actions) == 8
        assert actions["remote_start"]["fields"]["confirm"]["default"] is False
        assert "cursor" in actions["get_trips"]["fields"]
        for action, args in (
            ("ask_assistant", {"content": "test"}),
            ("set_charging_cost", {"amount": 0}),
        ):
            with pytest.raises(HomeAssistantError):
                await run(action, **args)
        request.assert_not_awaited()
        await enable_options(hass, entry, assistant=True, charge_cost=True)
        for amount in (-1, "1.123", "NaN"):
            with pytest.raises(HomeAssistantError):
                await run("set_charging_cost", amount=amount)
        with pytest.raises(HomeAssistantError):
            await run(
                "get_trips",
                start_time="2024-01-01 00:00:00",
                end_time="2026-01-01 00:00:00",
            )
        request.assert_not_awaited()
        await run("set_charging_cost", amount="25.80", points_deducted=True)
        request.assert_awaited_once_with(
            "/charging/cost/1", {"costAmount": 25.8, "pointsDeducted": True}
        )
        request.return_value = {
            "content": "response",
            "conversationId": "abc",
            "messageId": 1,
        }
        assert (
            await run("ask_assistant", content=" question ", conversation_id="abc")
        )["content"] == "response"
        request.assert_awaited_with(
            "/assistant/completions",
            {
                "content": "question",
                "carId": 1,
                "conversationId": "abc",
                "stream": False,
            },
            timeout=200,
        )
        request.return_value = {"vehicleId": 1, "charging": False}
        assert (await run("detect_charging"))["charging"] is False
        request.assert_awaited_with("/charging/detect/1")
        for action, detail, resource in (
            ("get_trips", "get_trip", "trips"),
            ("get_charge_records", "get_charge_record", "charge-records"),
        ):
            request.return_value = {"list": [], "nextCursor": None}
            result = await run(
                action,
                start_time="2026-01-01 00:00:00",
                end_time="2026-01-02 00:00:00",
                cursor="next",
            )
            assert result["list"] == []
            request.assert_awaited_with(
                f"/vehicles/1/{resource}",
                {
                    "startTime": "2026-01-01 00:00:00",
                    "endTime": "2026-01-02 00:00:00",
                    "pageSize": 50,
                    "cursor": "next",
                },
            )
            request.return_value = {"vehicleId": 1}
            await run(detail, record_id=55)
            request.assert_awaited_with(f"/vehicles/1/{resource}/55", None)
        await hass.config_entries.async_unload(entry.entry_id)
        with pytest.raises(HomeAssistantError):
            await run("detect_charging")


@pytest.mark.asyncio
async def test_mate_reconfigure(hass):
    with (
        patch.object(MateClient, "vehicles", return_value={"1": CARS["1"]}) as cars,
        patch.object(MateClient, "status", return_value={"battery": 0}),
    ):
        entry = (await start(hass, "mate", MATE_INPUT))["result"]
        await hass.async_block_till_done()
        before = entity_id(hass, entry, "sensor", "battery")
        flow = hass.config_entries.flow
        for url, expected in [
            ("https://unrelated.test", "wrong_vehicle"),
            (MATE_INPUT["url"], "reconfigure_successful"),
        ]:
            result = await flow.async_init(
                DOMAIN,
                context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
            )
            assert result["step_id"] == "mate"
            result = await flow.async_configure(
                result["flow_id"], {"url": url, "api_key": "replacement"}
            )
            assert result["reason"] == expected
            await hass.async_block_till_done()
        assert cars.await_count == 2
        assert entry.data["api_key"] == "replacement"
        assert entity_id(hass, entry, "sensor", "battery") == before
        await hass.config_entries.async_unload(entry.entry_id)
