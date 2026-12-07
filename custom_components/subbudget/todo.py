"""To-do list of open payments: tick an item in the dashboard to mark it paid."""

from __future__ import annotations

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SubBudgetConfigEntry
from .const import CURRENCY_CHF, CURRENCY_THB
from .entity import SubBudgetEntity
from .manager import SubBudgetManager, fmt_money


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SubBudgetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([OpenPaymentsTodo(entry.runtime_data)])


class OpenPaymentsTodo(SubBudgetEntity, TodoListEntity):
    """Manual / variable entries due until month end (or within 7 days), incl. overdue.

    Each entry appears once with its next due date; completing it advances
    that entry to its following due date.
    """

    _attr_icon = "mdi:checkbox-marked-circle-outline"
    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "open_payments")

    @property
    def todo_items(self) -> list[TodoItem]:
        """Only entries you have to act on: manual payments, bills to check, incomes to confirm.

        Automatic ones (standing orders, direct debits, card subscriptions,
        fixed income) are booked on their own and stay out of this list.
        """
        m = self.manager
        items: list[TodoItem] = []
        for sub in m.open_payments():
            due = m.next_due(sub.subentry_id)
            other = CURRENCY_THB if sub.currency == CURRENCY_CHF else CURRENCY_CHF
            conv = m.convert(sub.amount, sub.currency, other)
            parts = [m.source_label(sub.payment_source) or f"Konto {sub.currency}"]
            if sub.is_variable:
                known = "Ø" if m.has_real_amount(sub.subentry_id) else "Schätzung"
                summary = f"{sub.name} – {known} ≈ {fmt_money(sub.amount)} {sub.currency}"
                parts.append(
                    "Rechnung prüfen und unter «Zahlung bestätigen» mit dem echten Betrag buchen"
                    " (abhaken bucht die Schätzung)"
                )
            else:
                summary = f"{sub.name} – {fmt_money(sub.amount)} {sub.currency}"
                if conv is not None:
                    parts.append(f"≈ {fmt_money(conv)} {other}")
                parts.append(
                    "Eingang prüfen, abhaken = verbucht" if sub.is_income else "selbst bezahlen, abhaken = verbucht"
                )
            if sub.is_income:
                summary = f"💰 {summary}"
            if sub.notes:
                parts.append(sub.notes)
            items.append(
                TodoItem(
                    uid=sub.subentry_id,
                    summary=summary,
                    status=TodoItemStatus.NEEDS_ACTION,
                    due=due,
                    description=" · ".join(parts),
                )
            )
        return items

    async def async_update_todo_item(self, item: TodoItem) -> None:
        if item.uid not in self.manager.subscriptions:
            raise HomeAssistantError("Unbekannter Eintrag")
        if item.status == TodoItemStatus.COMPLETED:
            await self.manager.async_mark_paid(item.uid)
        else:
            # Editing text/date is done via the entry's settings, not here.
            self.async_write_ha_state()
