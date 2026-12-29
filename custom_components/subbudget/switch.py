"""Dashboard form: is the booking a one-off expense outside the monthly budget?"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SubBudgetConfigEntry
from .entity import SubBudgetEntity
from .manager import SubBudgetManager


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SubBudgetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([SpecialSwitch(entry.runtime_data)])


class SpecialSwitch(SubBudgetEntity, SwitchEntity):
    _attr_icon = "mdi:star-outline"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "form_special")

    @property
    def is_on(self) -> bool:
        return bool(self.manager.draft.get("special"))

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.manager.set_draft("special", True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.manager.set_draft("special", False)
