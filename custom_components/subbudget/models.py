"""Data model and date math for subscriptions."""

from __future__ import annotations

import calendar
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .const import (
    ABO_CATEGORIES,
    CONF_ABO,
    CONF_AMOUNT,
    CONF_AUTO_ADVANCE,
    CONF_CATEGORY,
    CONF_CURRENCY,
    CONF_ENTRY_TYPE,
    CONF_INTERVAL,
    CONF_ACCOUNT,
    CONF_BANK,
    CONF_CREDIT_LIMIT,
    CONF_OWN_BALANCE,
    CONF_SETTLE_WITH,
    CONF_MODE,
    CONF_NOTES,
    CONF_PAYEE,
    CONF_OPENING_BALANCE,
    CONF_PAYMENT_SOURCE,
    CONF_REMINDER_DAYS,
    CONF_REMINDERS,
    CONF_START_DATE,
    DEFAULT_REMINDER_DAYS,
    INTERVAL_MONTHS,
    INTERVAL_WEEKS,
    MODE_AUTO,
    MODE_MANUAL,
    MODE_VARIABLE,
    MODES,
    MONTHLY_FACTOR,
    TYPE_EXPENSE,
    TYPE_INCOME,
)


def add_months(day: date, months: int, anchor_day: int) -> date:
    """Add months, keeping the anchor day (clamped to the month length)."""
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(anchor_day, calendar.monthrange(year, month)[1]))


@dataclass(frozen=True, slots=True)
class Subscription:
    """One recurring payment."""

    subentry_id: str
    name: str
    amount: float
    currency: str
    interval: str
    start_date: date
    category: str
    reminder_days: int
    mode: str
    notes: str
    entry_type: str = TYPE_EXPENSE
    reminders: bool = True
    payment_source: str | None = None
    payee: str = ""
    abo: bool = False
    # Variable bills: the entered estimate (``amount`` is the average of real payments)
    estimate: float | None = None

    @classmethod
    def from_data(cls, subentry_id: str, title: str, data: Mapping[str, Any]) -> Subscription:
        """Build from subentry data.

        Older entries only know ``auto_advance``: True -> auto, False -> manual.
        Reminders default to off for automatic entries, on otherwise.
        """
        mode = data.get(CONF_MODE)
        if mode not in MODES:
            mode = MODE_AUTO if data.get(CONF_AUTO_ADVANCE, True) else MODE_MANUAL
        reminders = data.get(CONF_REMINDERS)
        if reminders is None:
            reminders = mode != MODE_AUTO
        category = data.get(CONF_CATEGORY, "other")
        abo = data.get(CONF_ABO)
        return cls(
            subentry_id=subentry_id,
            name=title,
            amount=float(data[CONF_AMOUNT]),
            currency=data[CONF_CURRENCY],
            interval=data[CONF_INTERVAL],
            start_date=date.fromisoformat(data[CONF_START_DATE]),
            category=category,
            reminder_days=int(data.get(CONF_REMINDER_DAYS, DEFAULT_REMINDER_DAYS)),
            mode=mode,
            notes=data.get(CONF_NOTES) or "",
            entry_type=data.get(CONF_ENTRY_TYPE, TYPE_EXPENSE),
            reminders=bool(reminders),
            payment_source=data.get(CONF_PAYMENT_SOURCE) or None,
            payee=(data.get(CONF_PAYEE) or "").strip(),
            abo=bool(abo) if abo is not None else category in ABO_CATEGORIES,
        )

    @property
    def auto_advance(self) -> bool:
        """Booked and advanced automatically on the due date."""
        return self.mode == MODE_AUTO

    @property
    def is_variable(self) -> bool:
        return self.mode == MODE_VARIABLE

    @property
    def needs_action(self) -> bool:
        """You have to do something (pay / check the bill / confirm the income)."""
        return self.mode in (MODE_MANUAL, MODE_VARIABLE)

    @property
    def is_income(self) -> bool:
        return self.entry_type == TYPE_INCOME

    @property
    def monthly_amount(self) -> float:
        """Payment normalised to one month."""
        return self.amount * MONTHLY_FACTOR[self.interval]

    def next_after(self, day: date) -> date:
        """Return the occurrence that follows ``day`` (``day`` must be an occurrence)."""
        if self.interval in INTERVAL_WEEKS:
            return day + timedelta(weeks=INTERVAL_WEEKS[self.interval])
        return add_months(day, INTERVAL_MONTHS[self.interval], self.start_date.day)

    def period_key(self, day: date) -> tuple[int, int]:
        """Billing period a date falls into (month, quarter, year, week …)."""
        if self.interval in INTERVAL_WEEKS:
            year, week, _ = day.isocalendar()
            return (year, (week - 1) // INTERVAL_WEEKS[self.interval])
        months = INTERVAL_MONTHS[self.interval]
        return (day.year, (day.month - 1) // months)

    def occurrences(self, start: date, end: date) -> Iterator[date]:
        """Yield all due dates in [start, end]."""
        current = self.start_date
        index = 0
        while current <= end:
            if current >= start:
                yield current
            index += 1
            if self.interval in INTERVAL_WEEKS:
                current = self.start_date + timedelta(
                    weeks=INTERVAL_WEEKS[self.interval] * index
                )
            else:
                current = add_months(
                    self.start_date,
                    INTERVAL_MONTHS[self.interval] * index,
                    self.start_date.day,
                )


@dataclass(frozen=True, slots=True)
class Bank:
    """A bank (groups accounts)."""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class Account:
    """A bank account with a fixed currency."""

    id: str
    name: str
    bank_id: str
    currency: str
    opening_balance: float = 0.0

    @classmethod
    def from_data(cls, subentry_id: str, title: str, data: Mapping[str, Any]) -> Account:
        return cls(
            id=subentry_id,
            name=title,
            bank_id=data[CONF_BANK],
            currency=data[CONF_CURRENCY],
            opening_balance=float(data.get(CONF_OPENING_BALANCE) or 0),
        )


@dataclass(frozen=True, slots=True)
class Card:
    """A credit card settled via one bank account."""

    id: str
    name: str
    account_id: str
    credit_limit: float | None = None
    own_balance: bool = False
    settle_with: str | None = None

    @classmethod
    def from_data(cls, subentry_id: str, title: str, data: Mapping[str, Any]) -> Card:
        limit = data.get(CONF_CREDIT_LIMIT)
        return cls(
            id=subentry_id,
            name=title,
            account_id=data[CONF_ACCOUNT],
            credit_limit=float(limit) if limit else None,
            own_balance=bool(data.get(CONF_OWN_BALANCE, False)),
            settle_with=data.get(CONF_SETTLE_WITH) or None,
        )


@dataclass(slots=True)
class Transaction:
    """One booking. ``amount`` is always positive; ``entry_type`` gives the sign."""

    id: str
    date: date
    amount: float
    currency: str
    entry_type: str
    account_id: str | None
    card_id: str | None = None
    category: str = "other"
    description: str = ""
    subscription_id: str | None = None
    transfer_id: str | None = None
    original_amount: float | None = None
    original_currency: str | None = None
    # booked from the estimate of a variable bill; replaced by the real booking
    estimated: bool = False
    # one-off expense (car, renovation …): moves the balance, stays out of the monthly budget
    special: bool = False

    @property
    def signed(self) -> float:
        return self.amount if self.entry_type == TYPE_INCOME else -self.amount

    def amount_in(self, currency: str) -> float | None:
        """Amount as booked or as originally entered in ``currency``; None if it is in neither."""
        if self.currency == currency:
            return self.amount
        return self.original_amount if self.original_currency == currency else None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Transaction:
        return cls(
            id=data["id"],
            date=date.fromisoformat(data["date"]),
            amount=float(data["amount"]),
            currency=data["currency"],
            entry_type=data.get("entry_type", TYPE_EXPENSE),
            account_id=data.get("account_id"),
            card_id=data.get("card_id"),
            category=data.get("category", "other"),
            description=data.get("description", ""),
            subscription_id=data.get("subscription_id"),
            transfer_id=data.get("transfer_id"),
            original_amount=data.get("original_amount"),
            original_currency=data.get("original_currency"),
            estimated=bool(data.get("estimated", False)),
            special=bool(data.get("special", False)),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "date": self.date.isoformat(),
            "amount": self.amount,
            "currency": self.currency,
            "entry_type": self.entry_type,
            "account_id": self.account_id,
            "card_id": self.card_id,
            "category": self.category,
            "description": self.description,
            "subscription_id": self.subscription_id,
            "transfer_id": self.transfer_id,
            "original_amount": self.original_amount,
            "original_currency": self.original_currency,
            "estimated": self.estimated,
            "special": self.special,
        }
