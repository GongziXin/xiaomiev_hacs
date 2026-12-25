"""On-demand admin actions bound to a loaded vehicle, never a caller-supplied VID."""

from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.service import async_register_admin_service

from .api import ApiError
from .const import CLOUD, DOMAIN, MATE
from .data import MATE_TIME
from .schema import p

HISTORY = {"get_trips": "trips", "get_charge_records": "charge-records"}
DETAIL = {"get_trip": "trips", "get_charge_record": "charge-records"}
OPTIONS = {
    "ask_assistant": "assistant",
    "set_charging_cost": "charge_cost",
    "remote_start": "remote_start",
}


def _filters(args):
    try:
        start, end = (
            datetime.strptime(args[key], MATE_TIME)
            for key in ("start_time", "end_time")
        )
    except ValueError:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="time_range"
        ) from None
    if not timedelta(0) < end - start <= timedelta(days=366):
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="time_range"
        )
    body = {
        "startTime": start.strftime(MATE_TIME),
        "endTime": end.strftime(MATE_TIME),
        "pageSize": args["page_size"],
    }
    if args.get("cursor") is not None:
        body["cursor"] = args["cursor"]
    return body


def _amount(raw):
    try:
        amount = Decimal(str(raw))
        if (
            amount.is_finite()
            and 0 <= amount <= 10**9
            and amount == amount.quantize(Decimal("0.01"))
        ):
            return float(amount)
    except InvalidOperation:
        pass
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="cost_invalid"
    )


async def _mate_action(client, vid, action, args):
    if action == "detect_charging":
        return await client.detect_charging(vid)
    if action in HISTORY:
        return await client.history(vid, HISTORY[action], filters=_filters(args))
    if action in DETAIL:
        return await client.history(vid, DETAIL[action], record_id=args["record_id"])
    if action == "set_charging_cost":
        await client.set_charging_cost(
            vid, _amount(args["amount"]), args["points_deducted"]
        )
        return None
    if action == "ask_assistant":
        return await client.ask(vid, args["content"], args.get("conversation_id"))
    raise ValueError("Unknown action")


def register_services(hass):
    async def handle(call):
        args, action = call.data, call.service
        entry = hass.config_entries.async_get_entry(args["config_entry_id"])
        provider = CLOUD if action == "remote_start" else MATE
        if (
            entry is None
            or entry.domain != DOMAIN
            or entry.state != ConfigEntryState.LOADED
            or entry.data["provider"] != provider
            or (action in OPTIONS and not entry.options.get(OPTIONS[action]))
            or (action == "remote_start" and args["confirm"] is not True)
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="disabled"
            )
        coordinator = entry.runtime_data
        if action == "remote_start":
            await coordinator.control("remote_start", True)
            return None
        try:
            return await _mate_action(coordinator.client, coordinator.vid, action, args)
        except ApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="mate_failed"
            ) from err

    def register(action, fields, *, response=True):
        async_register_admin_service(
            hass,
            DOMAIN,
            action,
            handle,
            schema=p.Schema(
                {p.Required("config_entry_id"): str, **fields}, extra=p.PREVENT_EXTRA
            ),
            supports_response=SupportsResponse.ONLY
            if response
            else SupportsResponse.NONE,
        )

    for action in HISTORY:
        register(
            action,
            {
                p.Required("start_time"): str,
                p.Required("end_time"): str,
                p.Optional("page_size", default=50): p.All(
                    int, p.Range(min=1, max=100)
                ),
                p.Optional("cursor"): p.Any(int, str),
            },
        )
    for action in DETAIL:
        register(
            action,
            {p.Required("record_id"): p.All(p.Coerce(str), p.Match(r"^[0-9]+$"))},
        )
    register("detect_charging", {})
    register(
        "ask_assistant",
        {
            p.Required("content"): p.All(str, str.strip, p.Length(min=1, max=2000)),
            p.Optional("conversation_id"): str,
        },
    )
    register(
        "set_charging_cost",
        {
            p.Required("amount"): p.Any(int, float, str),
            p.Optional("points_deducted", default=False): bool,
        },
        response=False,
    )
    register("remote_start", {p.Required("confirm"): bool}, response=False)
