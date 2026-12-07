"""Config flow, options flow and subscription subentry flow."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util

from .const import (
    CATEGORIES,
    CONF_ACCOUNT,
    CONF_AMOUNT,
    CONF_AUTO_ADVANCE,
    CONF_BANK,
    CONF_CREDIT_LIMIT,
    CONF_OWN_BALANCE,
    CONF_SETTLE_WITH,
    CONF_BASE_CURRENCY,
    CONF_CATEGORY,
    CONF_CURRENCY,
    CONF_ENTRY_TYPE,
    CONF_INTERVAL,
    CONF_MANUAL_RATE,
    CONF_MODE,
    MODE_AUTO,
    MODE_MANUAL,
    MODES,
    CONF_NOTES,
    CONF_PAYEE,
    CONF_NOTIFY_ACTION,
    CONF_OPENING_BALANCE,
    CONF_PAYMENT_SOURCE,
    CONF_PERSISTENT,
    CONF_RATE_ENTITY,
    CONF_REMINDER_DAYS,
    CONF_REMINDER_TIME,
    CONF_REMINDERS,
    CONF_START_DATE,
    CURRENCIES,
    CURRENCY_CHF,
    DEFAULT_RATE_ENTITY,
    DEFAULT_REMINDER_DAYS,
    DEFAULT_REMINDER_TIME,
    DOMAIN,
    ENTRY_TYPES,
    INTERVALS,
    SUBENTRY_ACCOUNT,
    SUBENTRY_BANK,
    SUBENTRY_CARD,
    SUBENTRY_TYPE,
    TYPE_EXPENSE,
)

_NOTIFY_RE = re.compile(r"^notify\.[a-z0-9_]+$")


def _settings_schema() -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_BASE_CURRENCY, default=CURRENCY_CHF): selector.SelectSelector(
                selector.SelectSelectorConfig(options=CURRENCIES, mode=selector.SelectSelectorMode.LIST)
            ),
            vol.Required(CONF_REMINDER_TIME, default=DEFAULT_REMINDER_TIME): selector.TimeSelector(),
            vol.Optional(CONF_NOTIFY_ACTION): selector.TextSelector(),
            vol.Required(CONF_PERSISTENT, default=True): selector.BooleanSelector(),
            vol.Optional(CONF_RATE_ENTITY): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            vol.Optional(CONF_MANUAL_RATE): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, step="any", mode=selector.NumberSelectorMode.BOX
                )
            ),
        }
    )


def _validate_settings(hass: HomeAssistant, user_input: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if raw := user_input.get(CONF_NOTIFY_ACTION):
        targets = [t.strip() for t in raw.split(",") if t.strip()]
        if not all(_NOTIFY_RE.match(t) for t in targets):
            errors[CONF_NOTIFY_ACTION] = "invalid_notify"
        elif not all(
            hass.states.get(t) is not None or hass.services.has_service("notify", t.split(".", 1)[1])
            for t in targets
        ):
            errors[CONF_NOTIFY_ACTION] = "notify_not_found"
        else:
            user_input[CONF_NOTIFY_ACTION] = ", ".join(targets)
    return errors


class SubBudgetConfigFlow(ConfigFlow, domain=DOMAIN):
    """Main config flow (one hub)."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_settings(self.hass, user_input)
            if not errors:
                return self.async_create_entry(title="SubBudget", data={}, options=user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                _settings_schema(), user_input or {CONF_RATE_ENTITY: DEFAULT_RATE_ENTITY}
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SubBudgetOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {
            SUBENTRY_BANK: BankSubentryFlow,
            SUBENTRY_ACCOUNT: AccountSubentryFlow,
            SUBENTRY_CARD: CardSubentryFlow,
            SUBENTRY_TYPE: SubscriptionSubentryFlow,
        }


class SubBudgetOptionsFlow(OptionsFlow):
    """Change hub settings."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_settings(self.hass, user_input)
            if not errors:
                return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                _settings_schema(), user_input or dict(self.config_entry.options)
            ),
            errors=errors,
        )


def _subentries(entry: ConfigEntry, subentry_type: str) -> dict[str, Any]:
    return {sid: sub for sid, sub in entry.subentries.items() if sub.subentry_type == subentry_type}


def _account_label(entry: ConfigEntry, sid: str) -> str:
    sub = entry.subentries[sid]
    bank = entry.subentries.get(sub.data.get(CONF_BANK))
    prefix = f"{bank.title} · " if bank else ""
    return f"{prefix}{sub.title} ({sub.data.get(CONF_CURRENCY)})"


def _account_options(entry: ConfigEntry) -> list[selector.SelectOptionDict]:
    return [
        selector.SelectOptionDict(value=sid, label=_account_label(entry, sid))
        for sid in _subentries(entry, SUBENTRY_ACCOUNT)
    ]


def _source_options(entry: ConfigEntry) -> list[selector.SelectOptionDict]:
    """Accounts and credit cards a payment can be booked on."""
    options = _account_options(entry)
    for sid, card in _subentries(entry, SUBENTRY_CARD).items():
        acc_id = card.data.get(CONF_ACCOUNT)
        acc = f" → {_account_label(entry, acc_id)}" if acc_id in entry.subentries else ""
        options.append(selector.SelectOptionDict(value=sid, label=f"💳 {card.title}{acc}"))
    return options


def source_currency(entry: ConfigEntry, source_id: str | None) -> str | None:
    """Currency of the account behind an account or card id."""
    sub = entry.subentries.get(source_id) if source_id else None
    if sub is None:
        return None
    if sub.subentry_type == SUBENTRY_CARD:
        sub = entry.subentries.get(sub.data.get(CONF_ACCOUNT))
        if sub is None:
            return None
    return sub.data.get(CONF_CURRENCY)


def _subscription_schema(entry: ConfigEntry) -> vol.Schema:
    sources = _source_options(entry)
    source_field: dict[Any, Any] = {}
    if sources:
        source_field[vol.Optional(CONF_PAYMENT_SOURCE)] = selector.SelectSelector(
            selector.SelectSelectorConfig(options=sources, mode=selector.SelectSelectorMode.DROPDOWN)
        )
    return vol.Schema(
        {
            vol.Required(CONF_ENTRY_TYPE, default=TYPE_EXPENSE): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=ENTRY_TYPES,
                    translation_key="entry_type",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Required(CONF_NAME): selector.TextSelector(),
            vol.Required(CONF_AMOUNT): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, step=0.01, mode=selector.NumberSelectorMode.BOX)
            ),
            **source_field,
            vol.Optional(CONF_PAYEE): selector.TextSelector(),
            vol.Required(CONF_CURRENCY, default=CURRENCY_CHF): selector.SelectSelector(
                selector.SelectSelectorConfig(options=CURRENCIES, mode=selector.SelectSelectorMode.LIST)
            ),
            vol.Required(CONF_INTERVAL, default="monthly"): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=INTERVALS,
                    translation_key="interval",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(CONF_START_DATE): selector.DateSelector(),
            vol.Required(CONF_CATEGORY, default="other"): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=CATEGORIES,
                    translation_key="category",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(CONF_REMINDER_DAYS, default=DEFAULT_REMINDER_DAYS): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=60, step=1, mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required(CONF_MODE, default=MODE_AUTO): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=MODES,
                    translation_key="mode",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Required(CONF_REMINDERS, default=REMINDERS_DEFAULT): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[REMINDERS_DEFAULT, "on", "off"],
                    translation_key="reminders",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(CONF_NOTES): selector.TextSelector(
                selector.TextSelectorConfig(multiline=True)
            ),
        }
    )


REMINDERS_DEFAULT = "default"


def form_values(data: dict[str, Any]) -> dict[str, Any]:
    """Stored subscription data -> form values (also for entries from older versions)."""
    values = dict(data)
    if values.get(CONF_MODE) not in MODES:
        values[CONF_MODE] = MODE_AUTO if values.get(CONF_AUTO_ADVANCE, True) else MODE_MANUAL
    reminders = values.get(CONF_REMINDERS)
    values[CONF_REMINDERS] = REMINDERS_DEFAULT if reminders is None else ("on" if reminders else "off")
    return values


def clean_subscription(entry: ConfigEntry, user_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Normalise subscription input; the account's currency wins over the chosen one.

    Reminders "default" is not stored, so it follows the mode (automatic: off).
    """
    data = dict(user_input)
    name = data.pop(CONF_NAME).strip()
    data[CONF_REMINDER_DAYS] = int(data[CONF_REMINDER_DAYS])
    reminders = data.pop(CONF_REMINDERS, REMINDERS_DEFAULT)
    if isinstance(reminders, bool):
        data[CONF_REMINDERS] = reminders
    elif reminders in ("on", "off"):
        data[CONF_REMINDERS] = reminders == "on"
    if data.get(CONF_MODE) not in MODES:
        data[CONF_MODE] = MODE_AUTO if data.get(CONF_AUTO_ADVANCE, True) else MODE_MANUAL
    data[CONF_AUTO_ADVANCE] = data[CONF_MODE] == MODE_AUTO  # for older versions
    if currency := source_currency(entry, data.get(CONF_PAYMENT_SOURCE)):
        data[CONF_CURRENCY] = currency
    else:
        data.pop(CONF_PAYMENT_SOURCE, None)
    return name, data


class SubscriptionSubentryFlow(ConfigSubentryFlow):
    """Add / edit one subscription."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_AMOUNT] <= 0:
                errors[CONF_AMOUNT] = "invalid_amount"
            else:
                name, data = clean_subscription(self._get_entry(), user_input)
                return self.async_create_entry(title=name, data=data)
        suggested = user_input or {CONF_START_DATE: dt_util.now().date().isoformat()}
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_subscription_schema(self._get_entry()), suggested),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_AMOUNT] <= 0:
                errors[CONF_AMOUNT] = "invalid_amount"
            else:
                name, data = clean_subscription(self._get_entry(), user_input)
                return self.async_update_and_abort(
                    self._get_entry(), subentry, title=name, data=data
                )
        suggested = user_input or {CONF_NAME: subentry.title, **form_values(dict(subentry.data))}
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(_subscription_schema(self._get_entry()), suggested),
            errors=errors,
        )


class BankSubentryFlow(ConfigSubentryFlow):
    """Add / rename a bank."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            return self.async_create_entry(title=user_input[CONF_NAME].strip(), data={})
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_NAME): selector.TextSelector()}),
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            return self.async_update_and_abort(
                self._get_entry(), subentry, title=user_input[CONF_NAME].strip()
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_NAME): selector.TextSelector()}),
                {CONF_NAME: subentry.title},
            ),
        )


def _bank_selector(entry: ConfigEntry) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[
                selector.SelectOptionDict(value=sid, label=sub.title)
                for sid, sub in _subentries(entry, SUBENTRY_BANK).items()
            ],
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def _money_selector() -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(step=0.01, mode=selector.NumberSelectorMode.BOX)
    )


class AccountSubentryFlow(ConfigSubentryFlow):
    """Add / edit a bank account. The currency is fixed once created."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        entry = self._get_entry()
        if not _subentries(entry, SUBENTRY_BANK):
            return self.async_abort(reason="no_banks")
        if user_input is not None:
            data = dict(user_input)
            name = data.pop(CONF_NAME).strip()
            data[CONF_OPENING_BALANCE] = float(data.get(CONF_OPENING_BALANCE) or 0)
            return self.async_create_entry(title=name, data=data)
        schema = vol.Schema(
            {
                vol.Required(CONF_BANK): _bank_selector(entry),
                vol.Required(CONF_NAME): selector.TextSelector(),
                vol.Required(CONF_CURRENCY, default=CURRENCY_CHF): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=CURRENCIES, mode=selector.SelectSelectorMode.LIST)
                ),
                vol.Optional(CONF_OPENING_BALANCE, default=0): _money_selector(),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            data = {**subentry.data, **user_input}
            name = data.pop(CONF_NAME).strip()
            data[CONF_OPENING_BALANCE] = float(data.get(CONF_OPENING_BALANCE) or 0)
            return self.async_update_and_abort(entry, subentry, title=name, data=data)
        schema = vol.Schema(
            {
                vol.Required(CONF_BANK): _bank_selector(entry),
                vol.Required(CONF_NAME): selector.TextSelector(),
                vol.Optional(CONF_OPENING_BALANCE): _money_selector(),
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                schema, {CONF_NAME: subentry.title, **subentry.data}
            ),
            description_placeholders={"currency": subentry.data.get(CONF_CURRENCY, "")},
        )


SETTLE_ALONE = "none"


def _card_data(data: dict[str, Any]) -> dict[str, Any]:
    """Normalise the card form (no partner card = own bill)."""
    if data.get(CONF_SETTLE_WITH) in (None, "", SETTLE_ALONE):
        data.pop(CONF_SETTLE_WITH, None)
    return data


class CardSubentryFlow(ConfigSubentryFlow):
    """Add / edit a credit card linked to a settlement account."""

    def _schema(self, own_id: str | None = None) -> vol.Schema:
        partners = [
            selector.SelectOptionDict(value=sid, label=f"💳 {card.title}")
            for sid, card in _subentries(self._get_entry(), SUBENTRY_CARD).items()
            if sid != own_id and not card.data.get(CONF_SETTLE_WITH)
        ]
        return vol.Schema(
            {
                vol.Required(CONF_NAME): selector.TextSelector(),
                vol.Required(CONF_ACCOUNT): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=_account_options(self._get_entry()),
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(CONF_CREDIT_LIMIT): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=0, step=1, mode=selector.NumberSelectorMode.BOX)
                ),
                vol.Optional(CONF_OWN_BALANCE, default=False): selector.BooleanSelector(),
                vol.Optional(CONF_SETTLE_WITH, default=SETTLE_ALONE): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[selector.SelectOptionDict(value=SETTLE_ALONE, label="– eigene Rechnung –"), *partners],
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if not _subentries(self._get_entry(), SUBENTRY_ACCOUNT):
            return self.async_abort(reason="no_accounts")
        if user_input is not None:
            data = _card_data(dict(user_input))
            name = data.pop(CONF_NAME).strip()
            return self.async_create_entry(title=name, data=data)
        return self.async_show_form(step_id="user", data_schema=self._schema())

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            data = _card_data(dict(user_input))
            name = data.pop(CONF_NAME).strip()
            return self.async_update_and_abort(self._get_entry(), subentry, title=name, data=data)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                self._schema(subentry.subentry_id),
                {CONF_NAME: subentry.title, CONF_SETTLE_WITH: SETTLE_ALONE, **subentry.data},
            ),
        )
