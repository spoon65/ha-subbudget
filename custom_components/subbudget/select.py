"""Dashboard form: account/card, type, category, interval, budget fields, booking month."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SubBudgetConfigEntry
from .const import (
    CURRENCIES,
    CURRENCY_CHF,
    ENTRY_TYPES,
    EXPENSE_CATEGORIES,
    INTERVALS,
    MODE_AUTO,
    MODE_LABELS_DE,
    MODES,
    REMINDER_CHOICES,
    TRANSACTION_CATEGORIES,
    TYPE_EXPENSE,
    TYPE_INCOME,
    CATEGORY_LABELS_DE,
    INTERVAL_LABELS_DE,
)
from .entity import SubBudgetEntity
from .manager import SubBudgetManager

MONTH_CURRENT = "Aktueller Monat"
# The dashboard is German whatever language HA runs in, so the form shows German labels.
_LABELS: dict[str, str] = {
    **CATEGORY_LABELS_DE,
    **INTERVAL_LABELS_DE,
    TYPE_EXPENSE: "Ausgabe",
    TYPE_INCOME: "Einnahme",
    "account": "Kontowährung",
    **MODE_LABELS_DE,
    "cat": "Nach Kategorie (Streaming / Software)",
    "yes": "Ja, ist ein Abo",
    "no": "Nein, Fixkosten",
}
SOURCE_ALL = "Alle Konten & Karten"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SubBudgetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    m = entry.runtime_data
    async_add_entities(
        [
            SourceSelect(m),
            TransferTargetSelect(m),
            DraftSelect(m, "form_entry_type", "entry_type", lambda: ENTRY_TYPES, TYPE_EXPENSE, "mdi:swap-vertical"),
            DraftSelect(m, "form_category", "category", lambda: TRANSACTION_CATEGORIES, "other", "mdi:shape"),
            DraftSelect(m, "form_currency", "currency", lambda: ["account", *CURRENCIES], "account", "mdi:currency-sign"),
            DraftSelect(m, "form_interval", "interval", lambda: INTERVALS, "monthly", "mdi:repeat"),
            DraftSelect(m, "form_mode", "mode", lambda: MODES, MODE_AUTO, "mdi:robot-outline"),
            DraftSelect(m, "budget_currency", "budget_currency", lambda: CURRENCIES, CURRENCY_CHF, "mdi:currency-sign"),
            DraftSelect(
                m, "budget_category", "budget_category",
                lambda: EXPENSE_CATEGORIES, EXPENSE_CATEGORIES[0], "mdi:shape-outline",
            ),
            MonthSelect(m),
            ListSourceSelect(m),
            RecentSelect(m),
            ReminderSelect(m),
            EditSelect(m, "edit_target", "sub"),
            EditSelect(m, "edit_booking", "tx"),
            PaySelect(m),
            PaySourceSelect(m),
        ]
    )


class DraftSelect(SubBudgetEntity, SelectEntity):
    """One field of the dashboard input form."""

    def __init__(
        self,
        manager: SubBudgetManager,
        key: str,
        draft_key: str,
        options: Callable[[], list[str]],
        default: str,
        icon: str,
    ) -> None:
        super().__init__(manager, key)
        self._draft_key = draft_key
        self._options = options
        self._default = default
        self._attr_icon = icon

    @property
    def options(self) -> list[str]:
        return [_LABELS.get(k, k) for k in self._options()]

    @property
    def current_option(self) -> str:
        value = self.manager.draft.get(self._draft_key)
        if value is None and self._draft_key == "currency":
            value = "account"
        if value not in self._options():
            value = self._default
        return _LABELS.get(value, value)

    async def async_select_option(self, option: str) -> None:
        key = next((k for k in self._options() if _LABELS.get(k, k) == option), option)
        value = None if (self._draft_key == "currency" and key == "account") else key
        self.manager.set_draft(self._draft_key, value)


class SourceSelect(SubBudgetEntity, SelectEntity):
    """Account or credit card for the next booking (shown by name)."""

    _attr_icon = "mdi:bank-transfer"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "form_source")

    def _labels(self) -> dict[str, str]:
        m = self.manager
        ids = [*m.accounts, *m.cards]
        return {sid: m.source_label(sid) or sid for sid in ids}

    @property
    def options(self) -> list[str]:
        return list(self._labels().values()) or ["–"]

    @property
    def current_option(self) -> str | None:
        labels = self._labels()
        if not labels:
            return "–"  # no account yet: placeholder instead of "unknown"
        source = self.manager.draft_source()
        return labels.get(source) if source else None

    async def async_select_option(self, option: str) -> None:
        for sid, label in self._labels().items():
            if label == option:
                self.manager.set_draft("source", sid)
                return


class TransferTargetSelect(SubBudgetEntity, SelectEntity):
    """Target account of a transfer in the dashboard form (accounts only)."""

    _attr_icon = "mdi:bank-transfer-in"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "form_transfer_to")

    def _labels(self) -> dict[str, str]:
        m = self.manager
        return {aid: m.source_label(aid) or aid for aid in m.accounts}

    @property
    def options(self) -> list[str]:
        return list(self._labels().values()) or ["–"]

    @property
    def current_option(self) -> str | None:
        target = self.manager.draft_target()
        return self._labels().get(target, "–") if target else "–"

    async def async_select_option(self, option: str) -> None:
        for aid, label in self._labels().items():
            if label == option:
                self.manager.set_draft("transfer_to", aid)
                return


class MonthSelect(SubBudgetEntity, SelectEntity):
    """Which month the booking list shows (default: current month)."""

    _attr_icon = "mdi:calendar-month"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "booking_month")

    @staticmethod
    def _label(month: str) -> str:
        return f"{month[5:7]}.{month[:4]}"  # "2026-11" -> "11.2026"

    @property
    def options(self) -> list[str]:
        return [MONTH_CURRENT, *(self._label(mo) for mo in self.manager.booking_months())]

    @property
    def current_option(self) -> str:
        view = self.manager.view_month
        return self._label(view) if view in self.manager.booking_months() else MONTH_CURRENT

    async def async_select_option(self, option: str) -> None:
        self.manager.view_month = next(
            (mo for mo in self.manager.booking_months() if self._label(mo) == option), None
        )
        self.manager.signal()


class ListSourceSelect(SubBudgetEntity, SelectEntity):
    """Which account or card the booking list shows (default: all)."""

    _attr_icon = "mdi:filter-variant"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "booking_filter")

    def _labels(self) -> dict[str, str]:
        m = self.manager
        return {sid: m.source_label(sid) or sid for sid in [*m.accounts, *m.cards]}

    @property
    def options(self) -> list[str]:
        return [SOURCE_ALL, *self._labels().values()]

    @property
    def current_option(self) -> str:
        return self._labels().get(self.manager.view_source or "", SOURCE_ALL)

    async def async_select_option(self, option: str) -> None:
        self.manager.view_source = next((sid for sid, lbl in self._labels().items() if lbl == option), None)
        self.manager.signal()


class EditSelect(SubBudgetEntity, SelectEntity):
    """Pick a subscription (Fixkosten tab) or a booking (booking list) to change or delete."""

    _attr_icon = "mdi:pencil"

    def __init__(self, manager: SubBudgetManager, key: str, kind: str) -> None:
        super().__init__(manager, key)
        self._kind = kind

    @property
    def options(self) -> list[str]:
        return list(self.manager.edit_choices(self._kind))

    @property
    def current_option(self) -> str:
        return self.manager.edit_label(self._kind)

    async def async_select_option(self, option: str) -> None:
        self.manager.select_edit(option, self._kind)


class RecentSelect(SubBudgetEntity, SelectEntity):
    """Earlier booking texts: pick one to reuse the exact same description."""

    _attr_icon = "mdi:history"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "form_recent")

    @property
    def options(self) -> list[str]:
        return [self.manager.RECENT_NONE, *self.manager.recent_descriptions()]

    @property
    def current_option(self) -> str:
        text = self.manager.draft.get("description")
        return text if text in self.manager.recent_descriptions() else self.manager.RECENT_NONE

    async def async_select_option(self, option: str) -> None:
        self.manager.use_recent(option)


class ReminderSelect(SubBudgetEntity, SelectEntity):
    """When to remind: off, on the due day, or some days before."""

    _attr_icon = "mdi:bell-ring-outline"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "form_reminder")

    @property
    def options(self) -> list[str]:
        days = self.manager.draft_reminder_days()
        labels = list(REMINDER_CHOICES.values())
        if days not in REMINDER_CHOICES:  # e.g. 10 days set in the settings dialog
            labels.append(f"{days} Tage vorher")
        return labels

    @property
    def current_option(self) -> str:
        days = self.manager.draft_reminder_days()
        return REMINDER_CHOICES.get(days, f"{days} Tage vorher")

    async def async_select_option(self, option: str) -> None:
        days = next((d for d, label in REMINDER_CHOICES.items() if label == option), None)
        if days is None and option.endswith(" Tage vorher"):
            days = int(option.split()[0])
        if days is not None:
            self.manager.set_draft("reminder_days", days)


class PaySelect(SubBudgetEntity, SelectEntity):
    """Pick an open payment to confirm with the real amount."""

    _attr_icon = "mdi:cash-check"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "pay_entry")

    @property
    def options(self) -> list[str]:
        return list(self.manager.pay_choices())

    @property
    def current_option(self) -> str:
        return self.manager.pay_label()

    async def async_select_option(self, option: str) -> None:
        self.manager.select_pay(option)


class PaySourceSelect(SubBudgetEntity, SelectEntity):
    """Account or card for the payment to confirm (pre-set: the one stored with the entry)."""

    _attr_icon = "mdi:bank-transfer-out"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "pay_source")

    def _labels(self) -> dict[str, str]:
        m = self.manager
        return {sid: m.source_label(sid) or sid for sid in [*m.accounts, *m.cards]}

    @property
    def options(self) -> list[str]:
        return ["–", *self._labels().values()]

    @property
    def current_option(self) -> str:
        return self._labels().get(self.manager.draft_pay_source() or "", "–")

    async def async_select_option(self, option: str) -> None:
        # "–" goes back to the account stored with the entry
        self.manager.set_draft(
            "pay_source", next((sid for sid, label in self._labels().items() if label == option), None)
        )
