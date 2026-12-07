"""Sensors."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SubBudgetConfigEntry
from .const import (
    CURRENCIES,
    CURRENCY_CHF,
    CURRENCY_THB,
    DUE_SOON_DAYS,
    MAX_LISTED_TRANSACTIONS,
    TYPE_EXPENSE,
    TYPE_INCOME,
)
from .entity import ACCOUNT_TOTAL, SubBudgetEntity
from .manager import SubBudgetManager
from .models import Account, Bank, Card, Subscription


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SubBudgetConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    entities: list[SensorEntity] = [
        ExchangeRateSensor(manager),
        UpcomingPaymentSensor(manager),
        DueSoonSensor(manager),
        NetWorthSensor(manager),
        FixedCostsSensor(manager),
        TransactionsSensor(manager),
    ]
    for account in [*CURRENCIES, ACCOUNT_TOTAL]:
        for key in METRICS:
            entities.append(MoneySensor(manager, account, key))
        entities.append(SavingsRateSensor(manager, account))
        entities.append(MoneySensor(manager, account, "budget_remaining"))
        entities.append(MoneySensor(manager, account, "spent_this_month"))
        entities.append(BudgetUsedSensor(manager, account))
    async_add_entities(entities)
    for bid, bank in manager.banks.items():
        async_add_entities([BankBalanceSensor(manager, bank)], config_subentry_id=bid)
    for aid, acc in manager.accounts.items():
        async_add_entities([AccountBalanceSensor(manager, acc)], config_subentry_id=aid)
    for cid, card in manager.cards.items():
        cards = [CardSpentSensor(manager, card)]
        if card.own_balance and manager.card_root(cid) == cid:
            cards.append(CardOpenSensor(manager, card))
        async_add_entities(cards, config_subentry_id=cid)
    for sid, sub in manager.subscriptions.items():
        async_add_entities(
            [
                NextPaymentSensor(manager, sub),
                DaysUntilSensor(manager, sub),
                AmountSensor(manager, sub),
            ],
            config_subentry_id=sid,
        )


# --------------------------------------------------------------- per subscription
class NextPaymentSensor(SubBudgetEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, manager: SubBudgetManager, sub: Subscription) -> None:
        super().__init__(manager, "next_payment", sub)

    @property
    def native_value(self) -> date:
        return self.manager.next_due(self.sub.subentry_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.manager.payment_info(self.sub)


class DaysUntilSensor(SubBudgetEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_icon = "mdi:timer-sand"

    def __init__(self, manager: SubBudgetManager, sub: Subscription) -> None:
        super().__init__(manager, "days_until", sub)

    @property
    def native_value(self) -> int:
        return self.manager.days_until(self.sub.subentry_id)


class AmountSensor(SubBudgetEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2

    def __init__(self, manager: SubBudgetManager, sub: Subscription) -> None:
        super().__init__(manager, "amount", sub)
        self._attr_native_unit_of_measurement = sub.currency

    @property
    def native_value(self) -> float:
        return self.sub.amount

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        m = self.manager
        return {
            "monthly_chf": _r(m.convert(self.sub.monthly_amount, self.sub.currency, CURRENCY_CHF)),
            "monthly_thb": _r(m.convert(self.sub.monthly_amount, self.sub.currency, CURRENCY_THB)),
            "interval": self.sub.interval,
            "category": self.sub.category,
        }


# --------------------------------------------------------------------- hub
class ExchangeRateSensor(SubBudgetEntity, SensorEntity):
    _attr_native_unit_of_measurement = "THB/CHF"
    _attr_suggested_display_precision = 4
    _attr_icon = "mdi:swap-horizontal"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "exchange_rate")

    @property
    def native_value(self) -> float | None:
        return self.manager.rate

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rate = self.manager.rate
        return {
            "chf_per_thb": round(1 / rate, 6) if rate else None,
            "source": self.manager.rate_source,
            "last_update_success": self.manager.coordinator.last_update_success,
        }


class UpcomingPaymentSensor(SubBudgetEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:calendar-alert"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "upcoming_payment")

    @property
    def native_value(self) -> date | None:
        upcoming = self.manager.upcoming(income=False)
        return self.manager.next_due(upcoming[0].subentry_id) if upcoming else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        upcoming = self.manager.upcoming(income=False)
        return self.manager.payment_info(upcoming[0]) if upcoming else {}


class DueSoonSensor(SubBudgetEntity, SensorEntity):
    _attr_icon = "mdi:bell-ring"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "due_soon")

    @property
    def native_value(self) -> int:
        return len(self.manager.due_soon())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        m = self.manager
        soon = m.due_soon()
        return {
            "days": DUE_SOON_DAYS,
            "payments": [m.payment_info(s) for s in soon],
            "total_chf": _r(_sum(m.convert(s.amount, s.currency, CURRENCY_CHF) for s in soon)),
            "total_thb": _r(_sum(m.convert(s.amount, s.currency, CURRENCY_THB) for s in soon)),
        }


def _sum(values) -> float | None:
    total = 0.0
    for v in values:
        if v is None:
            return None
        total += v
    return total


def _r(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


# ------------------------------------------------------------------- budget
def month_bounds(today: date) -> tuple[date, date]:
    start = today.replace(day=1)
    nxt = (start + timedelta(days=32)).replace(day=1)
    return start, nxt - timedelta(days=1)


def year_bounds(today: date) -> tuple[date, date]:
    return date(today.year, 1, 1), date(today.year, 12, 31)


def _diff(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else round(a - b, 2)


# metric -> fn(manager, target currency, account filter or None)
Calc = Callable[[SubBudgetManager, str, str | None], float | None]


def _avg(income: bool) -> Calc:
    return lambda m, cur, acc: m.monthly_total(cur, income, acc)


def _actual(income: bool, bounds) -> Calc:
    return lambda m, cur, acc: m.period_total(cur, income, *bounds(m.today()), acc)


def _balance(inc: Calc, exp: Calc) -> Calc:
    return lambda m, cur, acc: _diff(inc(m, cur, acc), exp(m, cur, acc))


def budget_status(m: SubBudgetManager, cur: str, acc: str | None) -> dict[str, Any] | None:
    """Planned vs. actual this month: one currency, or (acc=None) all converted to ``cur``."""
    bounds = month_bounds(m.today())
    if acc is None:
        return m.total_budget_status(cur, *bounds)
    return m.budget_status(acc, *bounds)


def _status_value(key: str) -> Calc:
    def calc(m: SubBudgetManager, cur: str, acc: str | None) -> float | None:
        status = budget_status(m, cur, acc)
        return None if status is None else status[key]

    return calc


METRICS: dict[str, tuple[Calc, str]] = {
    "income_avg_month": (_avg(True), "mdi:cash-plus"),
    "expenses_avg_month": (_avg(False), "mdi:cash-minus"),
    "balance_avg_month": (_balance(_avg(True), _avg(False)), "mdi:scale-balance"),
    "income_this_month": (_actual(True, month_bounds), "mdi:calendar-arrow-left"),
    "expenses_this_month": (_actual(False, month_bounds), "mdi:calendar-arrow-right"),
    "balance_this_month": (
        _balance(_actual(True, month_bounds), _actual(False, month_bounds)),
        "mdi:calendar-check",
    ),
    "open_this_month": (
        lambda m, cur, acc: m.open_until(cur, month_bounds(m.today())[1], False, acc),
        "mdi:calendar-alert",
    ),
    "income_this_year": (_actual(True, year_bounds), "mdi:calendar-arrow-left"),
    "expenses_this_year": (_actual(False, year_bounds), "mdi:calendar-arrow-right"),
    "balance_this_year": (
        _balance(_actual(True, year_bounds), _actual(False, year_bounds)),
        "mdi:calendar-check",
    ),
}
EXTRA: dict[str, tuple[Calc, str]] = {
    "budget_remaining": (_status_value("remaining"), "mdi:wallet"),
    "spent_this_month": (_status_value("spent"), "mdi:cart-outline"),
}


class MoneySensor(SubBudgetEntity, SensorEntity):
    """Money figure for one account (own currency) or the converted total."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2

    def __init__(self, manager: SubBudgetManager, account: str, key: str) -> None:
        super().__init__(manager, key, account=account)
        self._calc, self._attr_icon = {**METRICS, **EXTRA}[key]
        self._filter = None if account == ACCOUNT_TOTAL else account
        self._currency = manager.base_currency if account == ACCOUNT_TOTAL else account
        self._attr_native_unit_of_measurement = self._currency

    @property
    def native_value(self) -> float | None:
        return self._calc(self.manager, self._currency, self._filter)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self._filter is not None:
            return None
        return {
            "chf": self._calc(self.manager, CURRENCY_CHF, None),
            "thb": self._calc(self.manager, CURRENCY_THB, None),
        }


class SavingsRateSensor(SubBudgetEntity, SensorEntity):
    """Share of average monthly income left after expenses."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:piggy-bank"

    def __init__(self, manager: SubBudgetManager, account: str) -> None:
        super().__init__(manager, "savings_rate", account=account)
        self._filter = None if account == ACCOUNT_TOTAL else account
        self._currency = manager.base_currency if account == ACCOUNT_TOTAL else account

    @property
    def native_value(self) -> float | None:
        income = self.manager.monthly_total(self._currency, True, self._filter)
        expenses = self.manager.monthly_total(self._currency, False, self._filter)
        if not income or expenses is None:
            return None
        return round((income - expenses) / income * 100, 1)


class BudgetUsedSensor(SubBudgetEntity, SensorEntity):
    """Share of the monthly budget used by this month's bookings (planned vs. actual)."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:chart-donut"
    _unrecorded_attributes = frozenset({"categories", "month_overview"})

    def __init__(self, manager: SubBudgetManager, account: str) -> None:
        super().__init__(manager, "budget_used", account=account)
        self._filter = None if account == ACCOUNT_TOTAL else account
        self._currency = manager.base_currency if account == ACCOUNT_TOTAL else account

    def _status(self) -> dict[str, Any] | None:
        return budget_status(self.manager, self._currency, self._filter)

    @property
    def native_value(self) -> float | None:
        # Same figure as "Budget verplant" in "Monat im Griff":
        # fixed costs due this month + variable spending, against the budget.
        return self.manager.budget_used_percent(self._filter, self._currency)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        status = self._status()
        if status is None:
            return None
        attrs = {"currency": self._currency, **status, "booked_percent": status["percent"]}
        if self._filter is not None:
            attrs["month_overview"] = self.manager.month_overview(self._filter)
        return attrs


# ------------------------------------------------------- accounts & bookings
def _tx_list(m: SubBudgetManager, txs) -> list[dict[str, Any]]:
    return [m.transaction_info(t) for t in txs[:MAX_LISTED_TRANSACTIONS]]


class AccountBalanceSensor(SubBudgetEntity, SensorEntity):
    """Current balance of one bank account (own currency)."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:bank"
    _unrecorded_attributes = frozenset({"transactions", "last_saved"})

    def __init__(self, manager: SubBudgetManager, account: Account) -> None:
        super().__init__(manager, "balance", obj=account)
        self._acc = account
        self._attr_native_unit_of_measurement = account.currency

    @property
    def native_value(self) -> float:
        return self.manager.balance(self._acc.id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        m = self.manager
        acc = self._acc
        start, end = month_bounds(m.today())
        view_start, view_end = m.view_bounds()
        other = CURRENCY_THB if acc.currency == CURRENCY_CHF else CURRENCY_CHF
        bank = m.banks.get(acc.bank_id)
        return {
            "account_id": acc.id,
            "bank": bank.name if bank else None,
            "bank_id": acc.bank_id,
            "currency": acc.currency,
            "opening_balance": acc.opening_balance,
            f"balance_{other.lower()}": _r(m.convert(m.balance(acc.id), acc.currency, other)),
            "income_this_month": m.sum_between(start, end, TYPE_INCOME, account_id=acc.id),
            "expenses_this_month": m.sum_between(start, end, TYPE_EXPENSE, account_id=acc.id),
            "cards": [c.name for c in m.cards.values() if c.account_id == acc.id],
            # Bookings of the month picked in the dashboard (default: current).
            "month": view_start.strftime("%Y-%m"),
            "transactions": _tx_list(m, m.transactions_between(view_start, view_end, account_id=acc.id)),
        }


class CardSpentSensor(SubBudgetEntity, SensorEntity):
    """Spending on a credit card in the current calendar month."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:credit-card-outline"
    _unrecorded_attributes = frozenset({"transactions", "last_saved"})

    def __init__(self, manager: SubBudgetManager, card: Card) -> None:
        super().__init__(manager, "card_spent_this_month", obj=card)
        self._card = card
        self._attr_native_unit_of_measurement = manager.source_currency(card.id)

    @property
    def native_value(self) -> float:
        start, end = month_bounds(self.manager.today())
        spent = self.manager.sum_between(start, end, TYPE_EXPENSE, card_id=self._card.id)
        refunds = self.manager.sum_between(start, end, TYPE_INCOME, card_id=self._card.id)
        return round(spent - refunds, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        m = self.manager
        card = self._card
        start, end = month_bounds(m.today())
        limit = card.credit_limit
        return {
            "card_id": card.id,
            "account": m.source_label(card.account_id),
            "account_id": card.account_id,
            "bank_id": m.accounts[card.account_id].bank_id if card.account_id in m.accounts else None,
            "credit_limit": limit,
            "available": round(limit - self.native_value, 2) if limit else None,
            "own_balance": m.card_has_balance(card.id),
            "settled_with": m.cards[m.card_root(card.id)].name if m.card_root(card.id) != card.id else None,
            "transactions": _tx_list(m, m.transactions_between(start, end, card_id=card.id)),
        }


class CardOpenSensor(SubBudgetEntity, SensorEntity):
    """Card with its own balance: what the next bill should be (bookings not yet settled).

    Covers every card billed together with this one.
    """

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:credit-card-clock-outline"
    _unrecorded_attributes = frozenset({"transactions"})

    def __init__(self, manager: SubBudgetManager, card: Card) -> None:
        super().__init__(manager, "card_open_balance", obj=card)
        self._card = card
        self._attr_native_unit_of_measurement = manager.source_currency(card.id)

    @property
    def native_value(self) -> float:
        return round(-self.manager.card_balance(self._card.id), 2) or 0.0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        m = self.manager
        card = self._card
        group = m.card_group(card.id)
        last = max(
            (t.date for t in m.transactions if t.card_id in group and t.transfer_id), default=None
        )
        # Bookings still unpaid: newest first until they add up to the open amount.
        open_amount = self.native_value
        txs, total = [], 0.0
        for t in sorted(
            (t for t in m.transactions if t.card_id in group and not t.transfer_id),
            key=lambda t: (t.date, t.id), reverse=True,
        ):
            if round(total, 2) >= open_amount:
                break
            txs.append(t)
            total += -t.signed
        limit = card.credit_limit
        return {
            "card_id": card.id,
            "cards": [m.cards[c].name for c in group],
            "account": m.source_label(card.account_id),
            "account_id": card.account_id,
            "last_settlement": last.isoformat() if last else None,
            # Typed bill in the dashboard form vs. what is recorded on the card
            "preview": m.card_settlement_preview(card.id, m.draft_bill(card.id), m.draft.get("date")),
            "available": round(limit - self.native_value, 2) if limit else None,
            "transactions": _tx_list(m, txs),
        }


class BankBalanceSensor(SubBudgetEntity, SensorEntity):
    """All accounts of a bank, converted to the main currency."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:bank-outline"

    def __init__(self, manager: SubBudgetManager, bank: Bank) -> None:
        super().__init__(manager, "bank_balance", obj=bank)
        self._bank = bank
        # A bank whose accounts all use one currency is shown in that
        # currency (e.g. a Thai bank in THB); mixed banks use the main one.
        currencies = {a.currency for a in manager.accounts.values() if a.bank_id == bank.id}
        self._currency = currencies.pop() if len(currencies) == 1 else manager.base_currency
        self._attr_native_unit_of_measurement = self._currency

    @property
    def native_value(self) -> float | None:
        return self.manager.net_worth(self._currency, self._bank.id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        m = self.manager
        by_cur = m.balances_by_currency(self._bank.id)
        return {
            "bank_id": self._bank.id,
            "chf": by_cur[CURRENCY_CHF],
            "thb": by_cur[CURRENCY_THB],
            "total_chf": m.net_worth(CURRENCY_CHF, self._bank.id),
            "total_thb": m.net_worth(CURRENCY_THB, self._bank.id),
            "accounts": [
                {"name": a.name, "currency": a.currency, "balance": m.balance(a.id)}
                for a in m.accounts.values()
                if a.bank_id == self._bank.id
            ],
        }


class FixedCostsSensor(SubBudgetEntity, SensorEntity):
    """Fixed-cost plan: recurring expenses per month, converted to the main currency."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:calendar-sync"
    _unrecorded_attributes = frozenset({
        "items", "totals", "converted", "payees",
        "chf_yearly", "chf_monthly", "thb_yearly", "thb_monthly",
    })

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "fixed_costs")
        self._attr_native_unit_of_measurement = manager.base_currency

    @property
    def native_value(self) -> float | None:
        return self.manager.fixed_cost_plan()["converted"][self.manager.base_currency]["per_month"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.manager.fixed_cost_plan()


class NetWorthSensor(SubBudgetEntity, SensorEntity):
    """Sum of all account balances, converted to the main currency."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:cash-multiple"

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "net_worth")
        self._attr_native_unit_of_measurement = manager.base_currency

    @property
    def native_value(self) -> float | None:
        return self.manager.net_worth(self.manager.base_currency)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        m = self.manager
        by_cur = m.balances_by_currency()
        return {
            "chf": by_cur[CURRENCY_CHF],
            "thb": by_cur[CURRENCY_THB],
            "total_chf": m.net_worth(CURRENCY_CHF),
            "total_thb": m.net_worth(CURRENCY_THB),
            "rate": m.rate,
        }


class TransactionsSensor(SubBudgetEntity, SensorEntity):
    """Bookings of the month picked in the dashboard (default: current month)."""

    _attr_icon = "mdi:format-list-bulleted"
    _unrecorded_attributes = frozenset({"transactions", "last_saved"})

    def __init__(self, manager: SubBudgetManager) -> None:
        super().__init__(manager, "transactions_this_month")

    @property
    def native_value(self) -> int:
        return len(self.manager.view_transactions())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        m = self.manager
        start, _ = m.view_bounds()
        txs = m.view_transactions()
        return {
            "month": start.strftime("%Y-%m"),
            "filter": m.source_label(m.view_source) if m.view_source else None,
            "transactions": _tx_list(m, txs),
            "last_saved": m.last_saved,
        }
