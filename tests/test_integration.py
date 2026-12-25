"""Exercise the actual HA flow manager, registry and lifecycle without a car."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from homeassistant import bootstrap, data_entry_flow, loader
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntries,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations

from custom_components.xiaomiev.api import AuthError, MateClient, Vehicle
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


def assert_secret_field(result, name):
    if hasattr(data_entry_flow, "probatio"):
        from probatio import to_field_list
    else:
        from voluptuous_serialize import convert as to_field_list

    fields = to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    field = next(item for item in fields if item["name"] == name)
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
        assert len(hass.states.async_all("binary_sensor")) == 2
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
async def test_discovery_translations(hass):
    assert DOMAIN in await loader.async_get_config_flows(hass)
    descriptions = await loader.async_get_integration_descriptions(hass)
    assert descriptions["custom"]["integration"][DOMAIN]["config_flow"]
    for language, label in [("zh-Hans", "电量"), ("en", "Battery")]:
        entities = await async_get_translations(hass, language, "entity", [DOMAIN])
        assert entities["component.xiaomiev.entity.sensor.battery.name"] == label
        forms = await async_get_translations(hass, language, "config", [DOMAIN])
        assert forms["component.xiaomiev.config.step.user.menu_options.mate"]
