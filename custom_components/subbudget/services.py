"""Services: bookings, transfers and subscriptions from scripts and dashboards."""

from __future__ import annotations

from datetime import date
from types import MappingProxyType
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .config_flow import clean_subscription
from .const import (
    CATEGORIES,
    CONF_AMOUNT,
    CONF_ABO,
    CONF_AUTO_ADVANCE,
    CONF_MODE,
    MODES,
    CONF_CATEGORY,
    CONF_CURRENCY,
    CONF_ENTRY_TYPE,
    CONF_INTERVAL,
    CONF_NOTES,
    CONF_PAYEE,
    CONF_PAYMENT_SOURCE,
    CONF_REMINDER_DAYS,
    CONF_REMINDERS,
    CONF_START_DATE,
    CURRENCIES,
    CURRENCY_CHF,
    DEFAULT_REMINDER_DAYS,
    DOMAIN,
    ENTRY_TYPES,
    INTERVALS,
    SERVICE_ADD_SUBSCRIPTION,
    SERVICE_ADD_TRANSACTION,
    SERVICE_ADD_TRANSFER,
    SERVICE_DELETE_TRANSACTION,
    SERVICE_EXPORT,
    SERVICE_GET_DASHBOARD,
    SERVICE_GET_TRANSACTIONS,
    SERVICE_MARK_PAID,
    SERVICE_MARK_SPECIAL,
    SERVICE_SET_BALANCE,
    SERVICE_SETTLE_CARD,
    SERVICE_SET_BUDGET,
    BUDGET_TOTAL,
    SUBENTRY_TYPE,
    TRANSACTION_CATEGORIES,
    TYPE_EXPENSE,
)
from .manager import SubBudgetManager

ATTR_SOURCE = "source"
ATTR_DATE = "date"
ATTR_DESCRIPTION = "description"
ATTR_TRANSACTION_ID = "transaction_id"
ATTR_SPECIAL = "special"
ATTR_FROM = "from_account"
ATTR_TO = "to_account"
ATTR_RECEIVED = "amount_received"
ATTR_BALANCE = "balance"
ATTR_ACCOUNT = "account"
ATTR_SUBSCRIPTION = "subscription"
ATTR_START = "start"
ATTR_END = "end"
ATTR_BANK = "bank"
ATTR_CARD = "card"
ATTR_BOOK_DIFFERENCE = "book_difference"

_AMOUNT = vol.All(vol.Coerce(float), vol.Range(min=0.01))

ADD_TRANSACTION_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_SOURCE): cv.string,
        vol.Required(CONF_AMOUNT): _AMOUNT,
        vol.Optional(CONF_ENTRY_TYPE, default=TYPE_EXPENSE): vol.In(ENTRY_TYPES),
        vol.Optional(CONF_CATEGORY, default="other"): vol.In(TRANSACTION_CATEGORIES),
        vol.Optional(ATTR_DESCRIPTION, default=""): cv.string,
        vol.Optional(ATTR_DATE): cv.date,
        vol.Optional(CONF_CURRENCY): vol.In(CURRENCIES),
        vol.Optional(ATTR_SPECIAL, default=False): cv.boolean,
    }
)
MARK_SPECIAL_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_TRANSACTION_ID): cv.string,
        vol.Optional(ATTR_SPECIAL, default=True): cv.boolean,
    }
)
DELETE_TRANSACTION_SCHEMA = vol.Schema({vol.Required(ATTR_TRANSACTION_ID): cv.string})
ADD_TRANSFER_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_FROM): cv.string,
        vol.Required(ATTR_TO): cv.string,
        vol.Required(CONF_AMOUNT): _AMOUNT,
        vol.Optional(ATTR_RECEIVED): _AMOUNT,
        vol.Optional(ATTR_DATE): cv.date,
        vol.Optional(ATTR_DESCRIPTION, default=""): cv.string,
    }
)
SET_BALANCE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ACCOUNT): cv.string,
        vol.Required(ATTR_BALANCE): vol.Coerce(float),
        vol.Optional(ATTR_DATE): cv.date,
    }
)
SETTLE_CARD_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CARD): cv.string,
        vol.Required(CONF_AMOUNT): _AMOUNT,
        vol.Optional(ATTR_DATE): cv.date,
        vol.Optional(ATTR_BOOK_DIFFERENCE, default=True): cv.boolean,
        vol.Optional(ATTR_DESCRIPTION, default=""): cv.string,
    }
)
ADD_SUBSCRIPTION_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): cv.string,
        vol.Required(CONF_AMOUNT): _AMOUNT,
        vol.Optional(ATTR_SOURCE): cv.string,
        vol.Optional(CONF_CURRENCY, default=CURRENCY_CHF): vol.In(CURRENCIES),
        vol.Optional(CONF_INTERVAL, default="monthly"): vol.In(INTERVALS),
        vol.Required(CONF_START_DATE): cv.date,
        vol.Optional(CONF_ENTRY_TYPE, default=TYPE_EXPENSE): vol.In(ENTRY_TYPES),
        vol.Optional(CONF_CATEGORY, default="other"): vol.In(CATEGORIES),
        vol.Optional(CONF_REMINDER_DAYS, default=DEFAULT_REMINDER_DAYS): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=60)
        ),
        vol.Optional(CONF_MODE): vol.In(MODES),
        vol.Optional(CONF_REMINDERS): cv.boolean,
        vol.Optional(CONF_ABO): cv.boolean,
        # older field: true = automatic, false = manual (used when mode is missing)
        vol.Optional(CONF_AUTO_ADVANCE): cv.boolean,
        vol.Optional(CONF_NOTES, default=""): cv.string,
        vol.Optional(CONF_PAYEE): cv.string,
    }
)
SET_BUDGET_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CURRENCY): vol.In(CURRENCIES),
        vol.Required(CONF_AMOUNT): vol.All(vol.Coerce(float), vol.Range(min=0)),
        vol.Optional(CONF_CATEGORY): vol.In(CATEGORIES),
    }
)
MARK_PAID_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_SUBSCRIPTION): cv.string,
        vol.Optional("book", default=True): cv.boolean,
        vol.Optional(CONF_AMOUNT): vol.All(vol.Coerce(float), vol.Range(min=0)),
        vol.Optional(ATTR_SOURCE): cv.string,
    }
)
GET_TRANSACTIONS_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_START): cv.date,
        vol.Optional(ATTR_END): cv.date,
        vol.Optional(ATTR_SOURCE): cv.string,
        vol.Optional(ATTR_BANK): cv.string,
    }
)


def _manager(hass: HomeAssistant) -> SubBudgetManager:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")


def _month(day: date) -> tuple[date, date]:
    from .sensor import month_bounds  # noqa: PLC0415 - avoid platform import at module load

    return month_bounds(day)


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's services (once, independent of entries)."""

    async def add_transaction(call: ServiceCall) -> ServiceResponse:
        m = _manager(hass)
        d = call.data
        tx = await m.async_add_transaction(
            m.find_source(d[ATTR_SOURCE]),
            d[CONF_AMOUNT],
            entry_type=d[CONF_ENTRY_TYPE],
            day=d.get(ATTR_DATE),
            category=d[CONF_CATEGORY],
            description=d[ATTR_DESCRIPTION],
            currency=d.get(CONF_CURRENCY),
            special=d[ATTR_SPECIAL],
        )
        return {"transaction": m.transaction_info(tx)}

    async def delete_transaction(call: ServiceCall) -> ServiceResponse:
        removed = await _manager(hass).async_delete_transaction(call.data[ATTR_TRANSACTION_ID])
        return {"removed": removed}

    async def mark_special(call: ServiceCall) -> ServiceResponse:
        m = _manager(hass)
        tx = await m.async_mark_special(call.data[ATTR_TRANSACTION_ID], call.data[ATTR_SPECIAL])
        return {"transaction": m.transaction_info(tx)}

    async def add_transfer(call: ServiceCall) -> ServiceResponse:
        m = _manager(hass)
        d = call.data
        src = m.find_source(d[ATTR_FROM], cards=False)
        dst = m.find_source(d[ATTR_TO], cards=False)
        if src == dst:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="same_account")
        out, inc = await m.async_add_transfer(
            src, dst, d[CONF_AMOUNT], d.get(ATTR_RECEIVED), d.get(ATTR_DATE), d[ATTR_DESCRIPTION]
        )
        return {"transfer_id": out.transfer_id, "sent": m.transaction_info(out), "received": m.transaction_info(inc)}

    async def set_balance(call: ServiceCall) -> ServiceResponse:
        m = _manager(hass)
        acc = m.find_source(call.data[ATTR_ACCOUNT], cards=False)
        tx = await m.async_set_balance(acc, call.data[ATTR_BALANCE], call.data.get(ATTR_DATE))
        return {"transaction": m.transaction_info(tx) if tx else None, "balance": m.balance(acc)}

    async def settle_card(call: ServiceCall) -> ServiceResponse:
        m = _manager(hass)
        d = call.data
        card = m.find_source(d[ATTR_CARD])
        if card not in m.cards:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="not_a_card",
                translation_placeholders={"value": d[ATTR_CARD]},
            )
        return await m.async_settle_card(
            card, d[CONF_AMOUNT], d.get(ATTR_DATE), d[ATTR_BOOK_DIFFERENCE], d[ATTR_DESCRIPTION]
        )

    async def add_subscription(call: ServiceCall) -> ServiceResponse:
        m = _manager(hass)
        d: dict[str, Any] = dict(call.data)
        source = d.pop(ATTR_SOURCE, None)
        if source:
            d[CONF_PAYMENT_SOURCE] = m.find_source(source)
        d[CONF_START_DATE] = d[CONF_START_DATE].isoformat()
        title, data = clean_subscription(m.entry, d)
        subentry = ConfigSubentry(
            data=MappingProxyType(data), subentry_type=SUBENTRY_TYPE, title=title, unique_id=None
        )
        hass.config_entries.async_add_subentry(m.entry, subentry)
        return {"subscription_id": subentry.subentry_id}

    async def set_budget(call: ServiceCall) -> None:
        d = call.data
        await _manager(hass).async_set_budget(
            d[CONF_CURRENCY], d[CONF_AMOUNT], d.get(CONF_CATEGORY) or BUDGET_TOTAL
        )

    async def mark_paid(call: ServiceCall) -> None:
        m = _manager(hass)
        source = call.data.get(ATTR_SOURCE)
        await m.async_mark_paid(
            m.find_subscription(call.data[ATTR_SUBSCRIPTION]),
            book=call.data["book"],
            amount=call.data.get(CONF_AMOUNT),
            source=m.find_source(source) if source else None,
        )

    async def export(call: ServiceCall) -> ServiceResponse:
        return await _manager(hass).async_export()

    async def get_dashboard(call: ServiceCall) -> ServiceResponse:
        from .dashboard import build_dashboard  # noqa: PLC0415

        return build_dashboard(hass, _manager(hass), call.data.get("style", "basic"))

    async def get_transactions(call: ServiceCall) -> ServiceResponse:
        m = _manager(hass)
        d = call.data
        start, end = _month(m.today())
        start = d.get(ATTR_START, start)
        end = d.get(ATTR_END, end)
        filters: dict[str, str | None] = {}
        if source := d.get(ATTR_SOURCE):
            sid = m.find_source(source)
            filters["card_id" if sid in m.cards else "account_id"] = sid
        if bank := d.get(ATTR_BANK):
            match = [b.id for b in m.banks.values() if bank in (b.id, b.name)]
            if not match:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="unknown_source",
                    translation_placeholders={"value": bank},
                )
            filters["bank_id"] = match[0]
        txs = m.transactions_between(start, end, **filters)
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "transactions": [m.transaction_info(t) for t in txs],
        }

    hass.services.async_register(
        DOMAIN, SERVICE_ADD_TRANSACTION, add_transaction, ADD_TRANSACTION_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_DELETE_TRANSACTION, delete_transaction, DELETE_TRANSACTION_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_MARK_SPECIAL, mark_special, MARK_SPECIAL_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_ADD_TRANSFER, add_transfer, ADD_TRANSFER_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_SET_BALANCE, set_balance, SET_BALANCE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_SETTLE_CARD, settle_card, SETTLE_CARD_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_ADD_SUBSCRIPTION, add_subscription, ADD_SUBSCRIPTION_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(DOMAIN, SERVICE_SET_BUDGET, set_budget, SET_BUDGET_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_MARK_PAID, mark_paid, MARK_PAID_SCHEMA)
    hass.services.async_register(
        DOMAIN, SERVICE_EXPORT, export, vol.Schema({}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_GET_DASHBOARD, get_dashboard,
        vol.Schema({vol.Optional("style", default="basic"): vol.In(["basic", "enhanced"])}),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_GET_TRANSACTIONS, get_transactions, GET_TRANSACTIONS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
