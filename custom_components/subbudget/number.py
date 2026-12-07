"""Monthly budget per account, editable from the dashboard."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SubBudgetConfigEntry
from .const import CURRENCIES
from .entity import SubBudgetEntity
from .manager import SubBudgetManager


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SubBudgetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    async_add_entities(
        [
            *(BudgetNumber(manager, cur) for cur in CURRENCIES),
            DraftNumber(manager, "form_amount", "amount", "mdi:cash"),
            DraftNumber(manager, "form_received", "received", "mdi:cash-plus"),
            DraftNumber(manager, "budget_amount", "budget_amount", "mdi:wallet-plus"),
        ]
    )


class BudgetNumber(SubBudgetEntity, NumberEntity):
    """Overall monthly spending budget of one currency.

    Without a typed-in value it follows the plan (all recurring expenses per
    month); typing a value fixes it, 0 switches back to the plan.
    """

    _attr_icon = "mdi:wallet-outline"
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 100_000_000
    _attr_native_step = 1

    def __init__(self, manager: SubBudgetManager, account: str) -> None:
        super().__init__(manager, "monthly_budget", account=account)
        self._attr_native_unit_of_measurement = account

    @property
    def native_value(self) -> float:
        return self.manager.budget(self.account) or 0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"automatic": self.manager.budget_is_auto(self.account)}

    async def async_set_native_value(self, value: float) -> None:
        if self.manager.budget_is_auto(self.account) and value == self.manager.budget(self.account):
            return  # unchanged auto value: keep following the plan
        await self.manager.async_set_budget(self.account, value)


class DraftNumber(SubBudgetEntity, NumberEntity):
    """Amount field of the dashboard form."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 100_000_000
    _attr_native_step = 0.01

    def __init__(self, manager: SubBudgetManager, key: str, draft_key: str, icon: str) -> None:
        super().__init__(manager, key)
        self._draft_key = draft_key
        self._attr_icon = icon

    @property
    def native_value(self) -> float:
        return self.manager.draft.get(self._draft_key) or 0

    async def async_set_native_value(self, value: float) -> None:
        self.manager.set_draft(self._draft_key, value)
