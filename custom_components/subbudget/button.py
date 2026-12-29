"""Buttons."""

from __future__ import annotations

from datetime import date
from types import MappingProxyType

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SubBudgetConfigEntry
from .const import (
    CONF_AMOUNT,
    CONF_CURRENCY,
    CONF_INTERVAL,
    CONF_START_DATE,
    INTERVAL_LABELS_DE,
    SUBENTRY_TYPE,
)
from .entity import SubBudgetEntity
from .manager import SubBudgetManager, fmt_money
from .models import Subscription


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SubBudgetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    async_add_entities(
        [
            CheckRemindersButton(manager),
            FormButton(manager, "test_notify", "mdi:bell-ring"),
            FormButton(manager, "save_booking", "mdi:content-save"),
            FormButton(manager, "settle_card", "mdi:credit-card-check"),
            FormButton(manager, "save_transfer", "mdi:bank-transfer"),
            FormButton(manager, "save_payment", "mdi:cash-check"),
            FormButton(manager, "save_subscription", "mdi:repeat"),
            FormButton(manager, "save_budget", "mdi:wallet"),
            ExportButton(manager),
            FormButton(manager, "save_edit", "mdi:content-save-edit"),
            FormButton(manager, "delete_edit", "mdi:delete"),
        ]
    )
    for sid, sub in manager.subscriptions.items():
        async_add_entities([MarkPaidButton(manager, sub)], config_subentry_id=sid)


class MarkPaidButton(SubBudgetEntity, ButtonEntity):
    """Advance the subscription to its next due date."""

    _attr_icon = "mdi:check-circle"

    def __init__(self, manager: SubBudgetManager, sub: Subscription) -> None:
        super().__init__(manager, "mark_paid", sub)

    async def async_press(self) -> None:
        await self.manager.async_mark_paid(self.sub.subentry_id)


class CheckRemindersButton(SubBudgetEntity, ButtonEntity):
    """Run the daily reminder check now (handy for testing)."""

    _attr_icon = "mdi:bell-check"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "check_reminders")

    async def async_press(self) -> None:
        await self.manager.async_daily_check()


class FormButton(SubBudgetEntity, ButtonEntity):
    """Submit the dashboard form as booking, subscription or budget."""

    def __init__(self, manager: SubBudgetManager, key: str, icon: str) -> None:
        super().__init__(manager, key)
        self._key = key
        self._attr_icon = icon

    async def async_press(self) -> None:
        m = self.manager
        if self._key == "save_booking":
            await m.async_submit_booking()
        elif self._key == "settle_card":
            await m.async_submit_settlement()
        elif self._key == "save_transfer":
            await m.async_submit_transfer()
        elif self._key == "save_payment":
            await m.async_submit_payment()
        elif self._key == "save_budget":
            await m.async_submit_budget()
        elif self._key == "save_edit":
            await m.async_save_edit()
        elif self._key == "delete_edit":
            await m.async_delete_edit()
        elif self._key == "test_notify":
            await m.async_test_notify()
        else:
            title, data = m.submit_subscription_data()
            for key in ("amount", "description", "date", "edit", "special"):
                m.draft.pop(key, None)
            first = date.fromisoformat(data[CONF_START_DATE]).strftime("%d.%m.%Y")
            m.note_saved(
                f"Abo: {title}, {fmt_money(data[CONF_AMOUNT])} {data[CONF_CURRENCY]}"
                f" {INTERVAL_LABELS_DE.get(data[CONF_INTERVAL], data[CONF_INTERVAL])}, erste Fälligkeit {first}"
            )
            self.hass.config_entries.async_add_subentry(
                m.entry,
                ConfigSubentry(
                    data=MappingProxyType(data), subentry_type=SUBENTRY_TYPE, title=title, unique_id=None
                ),
            )


class ExportButton(SubBudgetEntity, ButtonEntity):
    """Export bookings, fixed costs and accounts as CSV/JSON (links as notification)."""

    _attr_icon = "mdi:file-export"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "export")

    async def async_press(self) -> None:
        await self.manager.async_export()
