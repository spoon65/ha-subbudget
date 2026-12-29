"""State handling, currency conversion and reminders."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
import csv
import io
import json
import logging
from typing import Any

import aiohttp

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from homeassistant.util.ulid import ulid_now

from .const import (
    CATEGORY_LABELS_DE,
    MODE_AUTO,
    MODE_LABELS_DE,
    MODE_MANUAL,
    MODE_VARIABLE,
    MODES,
    VARIABLE_AVERAGE_OF,
    INTERVAL_LABELS_DE,
    REMINDER_OFF,
    CURRENCIES,
    MONTHLY_FACTOR,
    EXPENSE_CATEGORIES,
    CONF_BASE_CURRENCY,
    CONF_MANUAL_RATE,
    CONF_NOTIFY_ACTION,
    CONF_PERSISTENT,
    CONF_RATE_ENTITY,
    CURRENCY_CHF,
    CURRENCY_THB,
    DOMAIN,
    DUE_SOON_DAYS,
    EVENT_PAYMENT_DUE,
    RATE_API_URL,
    SIGNAL_UPDATE,
    SUBENTRY_ACCOUNT,
    SUBENTRY_BANK,
    SUBENTRY_CARD,
    SUBENTRY_TYPE,
    TYPE_EXPENSE,
    TYPE_INCOME,
    BUDGET_TOTAL,
    NON_BUDGET_CATEGORIES,
)
from .models import Account, Bank, Card, Subscription, Transaction

_LOGGER = logging.getLogger(__name__)


def fmt_money(value: float, digits: int = 2) -> str:
    """1234.5 -> 1'234.50 (Swiss style)."""
    return f"{value:,.{digits}f}".replace(",", "'")


class RateCoordinator(DataUpdateCoordinator[float]):
    """Fetches the CHF -> THB exchange rate (ECB data via frankfurter)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, manager: SubBudgetManager) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} exchange rate",
            update_interval=timedelta(hours=6),
        )
        self._manager = manager

    async def _async_update_data(self) -> float:
        manual = self.config_entry.options.get(CONF_MANUAL_RATE)
        if manual:
            return float(manual)
        try:
            session = async_get_clientsession(self.hass)
            async with session.get(
                RATE_API_URL, timeout=aiohttp.ClientTimeout(total=20)
            ) as resp:
                resp.raise_for_status()
                payload = await resp.json()
            rate = float(payload["rates"][CURRENCY_THB])
        except (aiohttp.ClientError, TimeoutError, KeyError, ValueError, TypeError) as err:
            if self._manager.last_rate:
                _LOGGER.warning(
                    "Exchange rate fetch failed (%s), using last known rate %s",
                    err,
                    self._manager.last_rate,
                )
                return self._manager.last_rate
            raise UpdateFailed(f"Exchange rate fetch failed: {err}") from err
        await self._manager.async_set_last_rate(rate)
        return rate


class SubBudgetManager:
    """Keeps next-due dates and does conversions/reminders."""

    coordinator: RateCoordinator

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, store: Store) -> None:
        self.hass = hass
        self.entry = entry
        self._store = store
        self._state: dict[str, dict[str, Any]] = {}
        self._known_real: dict[str, bool] = {}
        self.last_rate: float | None = None
        # {"CHF": {"_total": 3000, "food": 600}, "THB": {...}}
        self.budgets: dict[str, dict[str, float]] = {}
        self.subscriptions: dict[str, Subscription] = {}
        self.banks: dict[str, Bank] = {}
        self.accounts: dict[str, Account] = {}
        self.cards: dict[str, Card] = {}
        # Device registry ids of parent devices (hub, banks, accounts) by identifier
        self.device_ids: dict[str, str] = {}
        self.transactions: list[Transaction] = []
        # Dashboard input form (not persisted) and the month shown in the booking list
        self.draft: dict[str, Any] = {}
        self.view_month: str | None = None  # "YYYY-MM", None = current month
        self.view_source: str | None = None  # account/card id, None = all

    # ---------------------------------------------------------------- storage
    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.last_rate = data.get("last_rate")
        self.budgets = {
            cur: (value if isinstance(value, dict) else {BUDGET_TOTAL: value})
            for cur, value in data.get("budgets", {}).items()
        }
        stored: dict[str, dict[str, Any]] = data.get("subscriptions", {})

        self.transactions = [Transaction.from_dict(t) for t in data.get("transactions", [])]
        self._load_structure()
        today = self.today().isoformat()
        self._state = {}
        for sid, sub in self.subscriptions.items():
            st = stored.get(sid)
            # New subscription or start date changed -> reset schedule
            if not st or st.get("start") != sub.start_date.isoformat():
                st = {"start": sub.start_date.isoformat(), "next_due": sub.start_date.isoformat(), "last_paid": None}
            # Due dates before this day are not booked (no back-filling of history)
            st.setdefault("since", today)
            self._state[sid] = st
        self._roll_forward()
        await self._async_save()

    def _load_structure(self) -> None:
        """Read banks, accounts, cards and subscriptions from the subentries."""
        subs = self.entry.subentries.items()
        self.banks = {
            sid: Bank(sid, sub.title) for sid, sub in subs if sub.subentry_type == SUBENTRY_BANK
        }
        self.accounts = {
            sid: Account.from_data(sid, sub.title, sub.data)
            for sid, sub in subs
            if sub.subentry_type == SUBENTRY_ACCOUNT
        }
        self.cards = {
            sid: Card.from_data(sid, sub.title, sub.data)
            for sid, sub in subs
            if sub.subentry_type == SUBENTRY_CARD
        }
        self.subscriptions = {
            sid: Subscription.from_data(sid, sub.title, sub.data)
            for sid, sub in subs
            if sub.subentry_type == SUBENTRY_TYPE
        }
        self._refresh_variable()

    def _refresh_variable(self) -> None:
        """Estimated entries plan with what was really paid per period.

        All bookings linked to the entry are summed per billing period (one
        bill or many purchases, e.g. food), and the last
        ``VARIABLE_AVERAGE_OF`` completed periods are averaged. The running
        period never counts: an envelope like food is ticked off at the start
        of the month and filled during it. ``estimate`` keeps the entered
        amount; it is used until a completed period with payments exists.
        """
        today = self.today()
        for sid, sub in list(self.subscriptions.items()):
            if not sub.is_variable:
                continue
            base = sub.estimate if sub.estimate is not None else sub.amount
            current = sub.period_key(today)
            periods: dict[tuple[int, int], float] = {}
            for t in self.transactions:
                if t.subscription_id != sid or t.estimated:
                    continue
                # paid from an account in another currency: the bill's own amount counts
                if (paid := t.amount_in(sub.currency)) is None:
                    continue
                key = sub.period_key(t.date)
                if key < current:
                    periods[key] = periods.get(key, 0.0) + paid
            recent = [periods[k] for k in sorted(periods, reverse=True)[:VARIABLE_AVERAGE_OF]]
            self._known_real[sid] = bool(recent)
            amount = round(sum(recent) / len(recent), 2) if recent else base
            self.subscriptions[sid] = replace(sub, amount=amount, estimate=base)

    def has_real_amount(self, sid: str) -> bool:
        """Does an estimated entry already plan with real payments (Ø)?"""
        return self._known_real.get(sid, False)

    @staticmethod
    def _match_score(sub: Subscription, text: str) -> float:
        """How well a booking text fits an entry (0 = not at all).

        Exact name/payee beats "name contained in text" (longer names win, so
        "Auto Versicherung 1" beats "Auto"), which beats fuzzy similarity.
        """
        text = text.casefold().strip()
        if not text:
            return 0.0
        best = 0.0
        for key in (sub.name, sub.payee):
            key = key.casefold().strip()
            if not key:
                continue
            if key == text:
                score = 3.0
            elif key in text:
                score = 2.0 + len(key) / 1000
            elif len(text) >= 4 and text in key:
                score = 1.5
            else:
                ratio = SequenceMatcher(None, key, text).ratio()
                score = ratio if ratio >= 0.75 else 0.0
            best = max(best, score)
        return best

    @classmethod
    def _matches(cls, sub: Subscription, text: str) -> bool:
        """Does a booking text belong to this entry (name or payee)?"""
        return cls._match_score(sub, text) > 0

    def _best_match(self, tx: Transaction) -> Subscription | None:
        """The recurring entry whose name/payee fits a manual booking best, if any."""
        if tx.subscription_id in self.subscriptions or tx.transfer_id or tx.special or tx.category in NON_BUDGET_CATEGORIES:
            return None
        best, best_score = None, 0.0
        for sub in self.subscriptions.values():
            if sub.entry_type != tx.entry_type or sub.currency != tx.currency:
                continue
            score = self._match_score(sub, tx.description)
            if score > best_score:
                best, best_score = sub, score
        return best

    def _best_entry(self, tx: Transaction) -> Subscription | None:
        """The estimated entry a manual booking pays, if any (best match wins).

        All entries compete, so "Auto Versicherung 1 Gebühr" goes to the
        automatic "Auto Versicherung 1" (and is therefore not linked) instead
        of the estimated "Auto".
        """
        best = self._best_match(tx)
        return best if best and best.is_variable else None

    def _link_booking(self, tx: Transaction) -> Subscription | None:
        """Assign a manual booking to the estimated entry it pays (e.g. "Strom November")."""
        if sub := self._best_entry(tx):
            tx.subscription_id = sub.subentry_id
            # the real bill replaces an estimate booked when it was ticked off first
            self.transactions[:] = [
                t for t in self.transactions
                if not (t.estimated and t.subscription_id == sub.subentry_id
                        and abs((t.date - tx.date).days) <= 45)
            ]
        return sub

    def _link_recent(self, sub: Subscription, due: date, after: date | None = None) -> bool:
        """When an estimated entry is ticked off: link a matching booking around its due date.

        A booking already linked counts only if it is newer than the last tick
        (``after``), so last month's bill does not settle this one.
        """
        start = due - timedelta(days=45)
        for tx in sorted(self.transactions, key=lambda t: t.date, reverse=True):
            if start > tx.date:
                continue
            if tx.subscription_id == sub.subentry_id and not tx.estimated:
                if after is None or tx.date > after:
                    return True  # already linked when it was booked
                continue
            if (best := self._best_entry(tx)) and best.subentry_id == sub.subentry_id:
                tx.subscription_id = sub.subentry_id
                return True
        return False

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "last_rate": self.last_rate,
                "budgets": self.budgets,
                "subscriptions": self._state,
                "transactions": [t.as_dict() for t in self.transactions],
            }
        )

    async def async_set_last_rate(self, rate: float) -> None:
        if rate != self.last_rate:
            self.last_rate = rate
            await self._async_save()

    def signal(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_UPDATE.format(self.entry.entry_id))

    # ------------------------------------------------------------------ dates
    @staticmethod
    def today() -> date:
        return dt_util.now().date()

    def next_due(self, sid: str) -> date:
        return date.fromisoformat(self._state[sid]["next_due"])

    def last_paid(self, sid: str) -> date | None:
        value = self._state[sid].get("last_paid")
        return date.fromisoformat(value) if value else None

    def days_until(self, sid: str) -> int:
        return (self.next_due(sid) - self.today()).days

    def _roll_forward(self) -> bool:
        """Book automatic entries on their due day and advance them."""
        today = self.today()
        changed = False
        for sid, sub in self.subscriptions.items():
            if not sub.auto_advance:
                continue
            since = date.fromisoformat(self._state[sid].get("since", today.isoformat()))
            due = self.next_due(sid)
            # booked on the due day itself (standing order / direct debit runs that day)
            while due <= today:
                self._state[sid]["last_paid"] = due.isoformat()
                if due >= since:
                    self._book_subscription(sub, due)
                due = sub.next_after(due)
                changed = True
            self._state[sid]["next_due"] = due.isoformat()
        return changed

    async def async_mark_paid(
        self,
        sid: str,
        book: bool = True,
        amount: float | None = None,
        day: date | None = None,
        source: str | None = None,
    ) -> None:
        """Settle the current due date.

        - ``amount`` given: book exactly that amount (e.g. the real power bill).
        - variable bill without amount: link a booking made by hand (by name /
          payee); without one, book the estimate so the account still goes
          down (correct it later under "Buchung bearbeiten").
        - otherwise book the fixed amount; ``book=False`` only advances.

        ``source`` books this one payment on another account or card; the
        account stored with the entry stays as it is.
        """
        sub = self.subscriptions[sid]
        if source and self._needs_rate(sub, source):
            # check before anything is ticked off
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_rate")
        due = self.next_due(sid)
        prev = self._state[sid].get("last_paid")
        self._state[sid]["last_paid"] = self.today().isoformat()
        self._state[sid]["next_due"] = sub.next_after(due).isoformat()
        if amount is not None:
            self._book_subscription(sub, day or self.today(), amount, source=source)
        elif sub.is_variable:
            after = date.fromisoformat(prev) if prev else None
            if not self._link_recent(sub, due, after) and book:
                self._refresh_variable()  # book the current Ø of real payments if known
                sub = self.subscriptions[sid]
                self._book_subscription(sub, self.today(), estimated=True, source=source)
                self.note_saved(
                    f"{sub.name}: Schätzung {fmt_money(sub.amount)} {sub.currency} gebucht,"
                    " echten Betrag unter «Buchung bearbeiten» korrigieren"
                )
        elif book:
            self._book_subscription(sub, self.today(), source=source)
        self._refresh_variable()
        persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_{sid}")
        await self._async_save()
        self.signal()

    def _needs_rate(self, sub: Subscription, source: str) -> bool:
        """True if ``source`` has another currency than the entry and no rate is known."""
        cur = self.source_currency(source)
        return cur is not None and self.convert(1, sub.currency, cur) is None

    def _book_subscription(
        self,
        sub: Subscription,
        day: date,
        amount: float | None = None,
        estimated: bool = False,
        source: str | None = None,
    ) -> None:
        """Record a booking for one paid occurrence of a subscription.

        ``source`` overrides the stored account/card. If its currency differs,
        the amount is converted and the original amount is kept.
        """
        account_id, card_id = self.resolve_source(source or sub.payment_source)
        amount = round(amount, 2) if amount is not None else sub.amount
        currency = sub.currency
        original_amount = original_currency = None
        if source and (acc_cur := self.source_currency(source)) and acc_cur != currency:
            converted = self.convert(amount, currency, acc_cur)
            if converted is None:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_rate")
            original_amount, original_currency = amount, currency
            amount, currency = round(converted, 2), acc_cur
        self.transactions.append(
            Transaction(
                id=ulid_now(),
                date=day,
                amount=amount,
                currency=currency,
                entry_type=sub.entry_type,
                account_id=account_id,
                card_id=card_id,
                category=sub.category,
                description=sub.name,
                subscription_id=sub.subentry_id,
                original_amount=original_amount,
                original_currency=original_currency,
                estimated=estimated,
            )
        )

    # ------------------------------------------------- accounts & bookings
    def resolve_source(self, source_id: str | None) -> tuple[str | None, str | None]:
        """Map an account or card id to (account_id, card_id)."""
        if source_id in self.cards:
            return self.cards[source_id].account_id, source_id
        if source_id in self.accounts:
            return source_id, None
        return None, None

    def source_currency(self, source_id: str | None) -> str | None:
        account_id, _ = self.resolve_source(source_id)
        return self.accounts[account_id].currency if account_id in self.accounts else None

    def source_label(self, source_id: str | None) -> str | None:
        """Human readable name of an account or card."""
        if source_id in self.cards:
            card = self.cards[source_id]
            return f"💳 {card.name}"
        if source_id in self.accounts:
            acc = self.accounts[source_id]
            bank = self.banks.get(acc.bank_id)
            return f"{bank.name} · {acc.name}" if bank else acc.name
        return None

    def find_source(self, value: str, cards: bool = True) -> str:
        """Find an account (or card) by id, name or 'Bank / Account'."""
        candidates: dict[str, list[str]] = {}
        pool: dict[str, Account | Card] = {**self.accounts, **(self.cards if cards else {})}
        if value in pool:
            return value
        if value.startswith("sensor.") and (
            reg_entry := er.async_get(self.hass).async_get(value)
        ):
            # Balance sensor of an account or spending sensor of a card
            prefix = f"{self.entry.entry_id}_"
            for sid in pool:
                if reg_entry.unique_id.startswith(f"{prefix}{sid}_"):
                    return sid
        key = value.strip().casefold()
        for sid, obj in pool.items():
            names = {obj.name.casefold()}
            if isinstance(obj, Account) and (bank := self.banks.get(obj.bank_id)):
                names.add(f"{bank.name} / {obj.name}".casefold())
            if key in names:
                candidates.setdefault(key, []).append(sid)
        found = candidates.get(key, [])
        if len(found) == 1:
            return found[0]
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="ambiguous_source" if found else "unknown_source",
            translation_placeholders={"value": value},
        )

    def find_subscription(self, value: str) -> str:
        if value in self.subscriptions:
            return value
        found = [s.subentry_id for s in self.subscriptions.values() if s.name.casefold() == value.strip().casefold()]
        if len(found) == 1:
            return found[0]
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_subscription",
            translation_placeholders={"value": value},
        )

    def card_root(self, card_id: str) -> str:
        """Card whose bill also covers ``card_id`` (itself unless billed with another card)."""
        other = self.cards[card_id].settle_with if card_id in self.cards else None
        if other and other != card_id and other in self.cards:
            return other
        return card_id

    def card_group(self, card_id: str) -> list[str]:
        """All cards on the same bill as ``card_id`` (root first)."""
        root = self.card_root(card_id)
        return [root] + [cid for cid in self.cards if cid != root and self.card_root(cid) == root]

    def card_has_balance(self, card_id: str | None) -> bool:
        """True if bookings on this card stay on the card until the bill is booked."""
        return card_id in self.cards and self.cards[self.card_root(card_id)].own_balance

    def effective_account(self, tx: Transaction) -> str | None:
        """Account a booking belongs to (cards follow their current settlement account).

        Cards with their own balance keep their bookings: they reach the
        account only through the monthly bill (a transfer account -> card).
        """
        if tx.card_id in self.cards:
            if self.card_has_balance(tx.card_id):
                return None
            return self.cards[tx.card_id].account_id
        return tx.account_id

    def booking_account(self, tx: Transaction) -> str | None:
        """Account a booking is shown under for bank filters (cards: their settlement account)."""
        if tx.card_id in self.cards:
            return self.cards[self.card_root(tx.card_id)].account_id
        return tx.account_id

    def balance(self, account_id: str) -> float:
        acc = self.accounts[account_id]
        total = acc.opening_balance + sum(
            t.signed for t in self.transactions if self.effective_account(t) == account_id
        )
        return round(total, 2)

    def card_balance(self, card_id: str, day: date | None = None) -> float:
        """Balance of a card with its own balance (negative = still to pay).

        Covers every card on the same bill; ``day`` limits it to bookings up to that day.
        """
        group = set(self.card_group(card_id))
        return round(
            sum(
                t.signed for t in self.transactions
                if t.card_id in group and (day is None or t.date <= day)
            ),
            2,
        )

    def balances_by_currency(self, bank_id: str | None = None) -> dict[str, float]:
        result = {cur: 0.0 for cur in (CURRENCY_CHF, CURRENCY_THB)}
        for acc in self.accounts.values():
            if bank_id is None or acc.bank_id == bank_id:
                result[acc.currency] = round(result[acc.currency] + self.balance(acc.id), 2)
        # Open card bills are debts of the bank where the card is settled.
        for cid, card in self.cards.items():
            if not card.own_balance or self.card_root(cid) != cid or card.account_id not in self.accounts:
                continue
            acc = self.accounts[card.account_id]
            if bank_id is None or acc.bank_id == bank_id:
                result[acc.currency] = round(result[acc.currency] + self.card_balance(cid), 2)
        return result

    def net_worth(self, currency: str, bank_id: str | None = None) -> float | None:
        """Sum of all account balances, converted to ``currency``."""
        return self._sum(
            [(v, cur) for cur, v in self.balances_by_currency(bank_id).items()], currency
        )

    def transactions_between(
        self,
        start: date,
        end: date,
        account_id: str | None = None,
        card_id: str | None = None,
        bank_id: str | None = None,
    ) -> list[Transaction]:
        """Bookings in [start, end], newest first."""
        result = []
        for t in self.transactions:
            if not start <= t.date <= end:
                continue
            acc = self.effective_account(t)
            if account_id is not None and acc != account_id:
                continue
            if card_id is not None and t.card_id != card_id:
                continue
            bank_acc = self.booking_account(t)
            if bank_id is not None and (bank_acc not in self.accounts or self.accounts[bank_acc].bank_id != bank_id):
                continue
            result.append(t)
        return sorted(result, key=lambda t: (t.date, t.id), reverse=True)

    def sum_between(
        self, start: date, end: date, entry_type: str, **filters: str | None
    ) -> float:
        """Total of one booking type in [start, end] (same-currency filters only)."""
        return round(
            sum(
                t.amount
                for t in self.transactions_between(start, end, **filters)
                if t.entry_type == entry_type and t.transfer_id is None
            ),
            2,
        )

    def transaction_info(self, t: Transaction) -> dict[str, Any]:
        acc = self.effective_account(t)
        info = {
            "id": t.id,
            "date": t.date.isoformat(),
            "amount": t.amount,
            "signed_amount": t.signed,
            "currency": t.currency,
            "entry_type": t.entry_type,
            "category": t.category,
            "description": t.description,
            "account": self.source_label(acc),
            "card": self.cards[t.card_id].name if t.card_id in self.cards else None,
            "account_id": acc,
            "card_id": t.card_id,
        }
        if t.original_currency:
            info["original"] = f"{t.original_amount:,.2f} {t.original_currency}"
        # Ready-to-show columns for table cards.
        category = "other_income" if t.category == "other" and t.entry_type == TYPE_INCOME else t.category
        text = t.description or CATEGORY_LABELS_DE.get(category, category)
        # "booking" counts in totals; corrections and own transfers only move money around
        info["kind"] = "adjustment" if t.category == "adjustment" else "transfer" if t.transfer_id else "booking"
        info["text"] = f"{text} ({info['original']})" if "original" in info else text
        info["via"] = info["card"] or info["account"] or "–"
        if t.special:
            info["special"] = True
        if t.subscription_id:
            info["subscription_id"] = t.subscription_id
        if t.transfer_id:
            info["transfer_id"] = t.transfer_id
        return info

    async def async_add_transaction(
        self,
        source_id: str,
        amount: float,
        entry_type: str = TYPE_EXPENSE,
        day: date | None = None,
        category: str = "other",
        description: str = "",
        currency: str | None = None,
        special: bool = False,
    ) -> Transaction:
        """Book an expense/income on an account or card.

        ``currency`` may differ from the account currency (e.g. THB purchase on a
        CHF card); the amount is then converted with the current rate.
        """
        account_id, card_id = self.resolve_source(source_id)
        if account_id not in self.accounts:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_source",
                translation_placeholders={"value": source_id},
            )
        acc_cur = self.accounts[account_id].currency
        original_amount = original_currency = None
        if currency and currency != acc_cur:
            converted = self.convert(amount, currency, acc_cur)
            if converted is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="no_rate"
                )
            original_amount, original_currency = amount, currency
            amount = round(converted, 2)
        tx = Transaction(
            id=ulid_now(),
            date=day or self.today(),
            amount=round(amount, 2),
            currency=acc_cur,
            entry_type=entry_type,
            account_id=account_id,
            card_id=card_id,
            category=category,
            description=description,
            original_amount=original_amount,
            original_currency=original_currency,
            special=special and entry_type == TYPE_EXPENSE and category not in NON_BUDGET_CATEGORIES,
        )
        self.transactions.append(tx)
        if self._link_booking(tx):
            self._refresh_variable()
        await self._async_save()
        self.signal()
        return tx

    def _set_special(self, tx: Transaction, special: bool) -> None:
        """Flag/unflag a booking as one-off expense (nothing is saved here)."""
        if special and not tx.special:
            if tx.entry_type != TYPE_EXPENSE or tx.transfer_id or tx.category in NON_BUDGET_CATEGORIES:
                raise ServiceValidationError("Nur Ausgaben können Sonderausgaben sein.")
            sub = self.subscriptions.get(tx.subscription_id or "")
            if sub and not sub.is_variable:
                raise ServiceValidationError(
                    f"„{tx.description}“ ist eine Fixkosten-Zahlung und kann keine Sonderausgabe sein."
                )
            # no longer (part of) the bill of an estimated entry
            tx.subscription_id = None
        tx.special = special

    async def async_mark_special(self, transaction_id: str, special: bool = True) -> Transaction:
        """Take an existing booking out of the monthly budget (or put it back)."""
        tx = next((t for t in self.transactions if t.id == transaction_id), None)
        if tx is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_transaction",
                translation_placeholders={"value": transaction_id},
            )
        self._set_special(tx, special)
        self._link_booking(tx)
        self._refresh_variable()
        await self._async_save()
        self.signal()
        return tx

    async def async_add_transfer(
        self,
        from_id: str,
        to_id: str,
        amount: float,
        received: float | None = None,
        day: date | None = None,
        description: str = "",
    ) -> tuple[Transaction, Transaction]:
        """Move money between two accounts (e.g. CHF -> THB via Wise)."""
        src, dst = self.accounts[from_id], self.accounts[to_id]
        if received is None:
            received = self.convert(amount, src.currency, dst.currency)
            if received is None:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_rate")
        transfer_id = ulid_now()
        day = day or self.today()
        text = description or f"{self.source_label(from_id)} → {self.source_label(to_id)}"
        out = Transaction(
            id=ulid_now(), date=day, amount=round(amount, 2), currency=src.currency,
            entry_type=TYPE_EXPENSE, account_id=from_id, category="transfer",
            description=text, transfer_id=transfer_id,
        )
        inc = Transaction(
            id=ulid_now(), date=day, amount=round(received, 2), currency=dst.currency,
            entry_type=TYPE_INCOME, account_id=to_id, category="transfer",
            description=text, transfer_id=transfer_id,
        )
        self.transactions.extend([out, inc])
        await self._async_save()
        self.signal()
        return out, inc

    def card_settlement_preview(self, card_id: str, bill: float | None, day: date | None = None) -> dict[str, Any]:
        """What booking a card bill of ``bill`` would do (shown before it is booked)."""
        root = self.card_root(card_id)
        card = self.cards[root]
        day = day or self.today()
        recorded = round(-self.card_balance(root, day), 2)
        info: dict[str, Any] = {
            "card_id": root,
            "card": card.name,
            "cards": [self.cards[c].name for c in self.card_group(root)],
            "account_id": card.account_id,
            "account": self.source_label(card.account_id),
            "currency": self.source_currency(root),
            "date": day.isoformat(),
            "recorded": recorded,
            "bill": None if bill is None else round(bill, 2),
            "difference": None,
            "stays_open": None,
        }
        if bill is not None:
            diff = round(bill - recorded, 2)
            info["difference"] = diff
            # Bill smaller than recorded: the rest is booked after the cut-off and stays open.
            info["stays_open"] = round(-diff, 2) if diff < 0 else 0.0
        return info

    async def async_settle_card(
        self,
        card_id: str,
        bill: float,
        day: date | None = None,
        book_difference: bool = True,
        description: str = "",
    ) -> dict[str, Any]:
        """Book the monthly card bill: settlement account pays the card.

        - The bill is a transfer account -> card (not an expense, the purchases
          were already booked one by one).
        - If the bill is higher than what was recorded on the card, the
          difference is booked as an expense on the card (purchases or fees
          that were not entered), so budget and balances match the bank.
        - If it is lower, the rest stays open on the card for the next bill.
        """
        root = self.card_root(card_id)
        card = self.cards[root]
        if not card.own_balance:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="card_without_balance",
                translation_placeholders={"card": card.name},
            )
        if card.account_id not in self.accounts:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_source",
                translation_placeholders={"value": card.account_id},
            )
        day = day or self.today()
        info = self.card_settlement_preview(root, bill, day)
        currency = info["currency"]
        diff_tx = None
        if book_difference and info["difference"] > 0:
            diff_tx = Transaction(
                id=ulid_now(), date=day, amount=info["difference"], currency=currency,
                entry_type=TYPE_EXPENSE, account_id=card.account_id, card_id=root, category="other",
                description=f"{card.name}: Differenz zur Abrechnung (nicht erfasst)",
            )
            self.transactions.append(diff_tx)
        transfer_id = ulid_now()
        text = description or f"{card.name}: Abrechnung {day.strftime('%d.%m.%Y')}"
        out = Transaction(
            id=ulid_now(), date=day, amount=round(bill, 2), currency=currency,
            entry_type=TYPE_EXPENSE, account_id=card.account_id, category="transfer",
            description=text, transfer_id=transfer_id,
        )
        inc = Transaction(
            id=ulid_now(), date=day, amount=round(bill, 2), currency=currency,
            entry_type=TYPE_INCOME, account_id=card.account_id, card_id=root, category="transfer",
            description=text, transfer_id=transfer_id,
        )
        self.transactions.extend([out, inc])
        await self._async_save()
        self.signal()
        info.update(
            transfer_id=transfer_id,
            transaction_id=out.id,
            difference_booked=diff_tx.amount if diff_tx else 0.0,
            difference_transaction_id=diff_tx.id if diff_tx else None,
            open_after=round(-self.card_balance(root), 2),
        )
        return info

    async def async_set_balance(self, account_id: str, balance: float, day: date | None = None) -> Transaction | None:
        """Book a correction so the account shows ``balance``."""
        diff = round(balance - self.balance(account_id), 2)
        if not diff:
            return None
        acc = self.accounts[account_id]
        tx = Transaction(
            id=ulid_now(), date=day or self.today(), amount=abs(diff), currency=acc.currency,
            entry_type=TYPE_INCOME if diff > 0 else TYPE_EXPENSE, account_id=account_id,
            category="adjustment", description="Saldo-Korrektur",
        )
        self.transactions.append(tx)
        await self._async_save()
        self.signal()
        return tx

    async def async_delete_transaction(self, transaction_id: str) -> int:
        """Delete a booking (both legs of a transfer). Returns number removed."""
        match = next((t for t in self.transactions if t.id == transaction_id), None)
        if match is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_transaction",
                translation_placeholders={"value": transaction_id},
            )
        before = len(self.transactions)
        self.transactions = [
            t for t in self.transactions
            if t.id != transaction_id and (match.transfer_id is None or t.transfer_id != match.transfer_id)
        ]
        self._refresh_variable()
        await self._async_save()
        self.signal()
        return before - len(self.transactions)

    def upcoming(self, income: bool | None = None) -> list[Subscription]:
        subs = [s for s in self.subscriptions.values() if income is None or s.is_income == income]
        return sorted(subs, key=lambda s: self.next_due(s.subentry_id))

    def due_soon(self) -> list[Subscription]:
        return [
            s for s in self.upcoming(income=False)
            if self.days_until(s.subentry_id) <= DUE_SOON_DAYS
        ]

    # --------------------------------------------------------------- currency
    @property
    def rate_entity(self) -> str | None:
        return self.entry.options.get(CONF_RATE_ENTITY) or None

    def _entity_rate(self) -> float | None:
        if not self.rate_entity or not (state := self.hass.states.get(self.rate_entity)):
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        return value if value > 0 else None

    @property
    def rate_source(self) -> str:
        if self.entry.options.get(CONF_MANUAL_RATE):
            return "manual"
        if self._entity_rate():
            return self.rate_entity or "entity"
        return "ECB (frankfurter.dev)"

    @property
    def rate(self) -> float | None:
        """THB per 1 CHF: manual > Wise sensor > ECB > last known."""
        if manual := self.entry.options.get(CONF_MANUAL_RATE):
            return float(manual)
        if entity_rate := self._entity_rate():
            return entity_rate
        return self.coordinator.data if self.coordinator.data else self.last_rate

    def convert(self, amount: float, from_cur: str, to_cur: str) -> float | None:
        if from_cur == to_cur:
            return amount
        if not self.rate:
            return None
        if from_cur == CURRENCY_CHF and to_cur == CURRENCY_THB:
            return amount * self.rate
        if from_cur == CURRENCY_THB and to_cur == CURRENCY_CHF:
            return amount / self.rate
        return None

    @property
    def base_currency(self) -> str:
        return self.entry.options.get(CONF_BASE_CURRENCY, CURRENCY_CHF)

    def budget(self, currency: str, category: str = BUDGET_TOTAL) -> float | None:
        """Monthly budget. The overall one defaults to the plan (see ``planned_per_month``)."""
        value = self.budgets.get(currency, {}).get(category)
        if value:
            return float(value)
        if category == BUDGET_TOTAL:
            return self.planned_per_month(currency) or None
        return None

    def budget_is_auto(self, currency: str) -> bool:
        """True when the overall budget is taken from the plan (nothing typed in)."""
        return not self.budgets.get(currency, {}).get(BUDGET_TOTAL)

    def planned_per_month(self, currency: str) -> float:
        """All recurring expenses of a currency per month (yearly ones spread over 12)."""
        return float(
            round(
                sum(
                    s.monthly_amount
                    for s in self.subscriptions.values()
                    if not s.is_income and s.currency == currency
                )
            )
        )

    def category_budgets(self, currency: str) -> dict[str, float]:
        return {
            cat: float(v) for cat, v in self.budgets.get(currency, {}).items()
            if cat != BUDGET_TOTAL and v
        }

    async def async_set_budget(
        self, currency: str, value: float, category: str = BUDGET_TOTAL
    ) -> None:
        """Set a monthly budget (0 removes it)."""
        cur = self.budgets.setdefault(currency, {})
        if value:
            cur[category] = round(float(value), 2)
        else:
            cur.pop(category, None)
        await self._async_save()
        self.signal()

    def spent(
        self, currency: str, start: date, end: date, category: str | None = None, special: bool = False
    ) -> float:
        """Booked expenses in one currency (transfers and corrections excluded).

        One-off expenses are not part of the budget; ``special=True`` sums only those.
        """
        return round(
            sum(
                t.amount
                for t in self.transactions
                if t.currency == currency
                and t.entry_type == TYPE_EXPENSE
                and start <= t.date <= end
                and t.category not in NON_BUDGET_CATEGORIES
                and t.special == special
                and (category is None or t.category == category)
            ),
            2,
        )

    def still_due(
        self, currency: str, end: date, category: str | None = None
    ) -> float:
        """Subscription expenses still open until ``end`` (not yet booked)."""
        return round(
            sum(
                s.amount
                for s, _ in self.open_items(end, False, currency)
                if category is None or s.category == category
            ),
            2,
        )

    def budget_status(self, currency: str, start: date, end: date) -> dict[str, Any]:
        """Planned vs. actual for one currency, total and per category."""

        def line(budget: float | None, category: str | None) -> dict[str, Any]:
            spent = self.spent(currency, start, end, category)
            forecast = round(spent + self.still_due(currency, end, category), 2)
            return {
                "budget": budget,
                "spent": spent,
                "forecast": forecast,
                "remaining": round(budget - spent, 2) if budget else None,
                "percent": round(spent / budget * 100, 1) if budget else None,
            }

        status = line(self.budget(currency), None)
        status["special"] = self.spent(currency, start, end, special=True)
        status["categories"] = {
            cat: line(value, cat) for cat, value in sorted(self.category_budgets(currency).items())
        }
        return status

    def total_budget_status(self, currency: str, start: date, end: date) -> dict[str, Any] | None:
        """Both currencies' overall budgets converted into ``currency``."""
        budget = spent = forecast = 0.0
        has_budget = False
        for cur in (CURRENCY_CHF, CURRENCY_THB):
            st = self.budget_status(cur, start, end)
            values = [st["spent"], st["forecast"], st["budget"] or 0]
            converted = [self.convert(v, cur, currency) for v in values]
            if None in converted:
                return None
            spent += converted[0]
            forecast += converted[1]
            budget += converted[2]
            has_budget = has_budget or bool(st["budget"])
        if not has_budget:
            return {"budget": None, "spent": round(spent, 2), "forecast": round(forecast, 2), "remaining": None, "percent": None}
        return {
            "budget": round(budget, 2),
            "spent": round(spent, 2),
            "forecast": round(forecast, 2),
            "remaining": round(budget - spent, 2),
            "percent": round(spent / budget * 100, 1),
        }

    def _subs(self, income: bool, account: str | None) -> list[Subscription]:
        """Entries of one kind, optionally only those booked on one account (currency)."""
        return [
            s for s in self.subscriptions.values()
            if s.is_income == income and (account is None or s.currency == account)
        ]

    def _sum(self, items: list[tuple[float, str]], currency: str) -> float | None:
        total = 0.0
        for amount, cur in items:
            value = self.convert(amount, cur, currency)
            if value is None:
                return None
            total += value
        return round(total, 2)

    def monthly_total(
        self, currency: str, income: bool = False, account: str | None = None
    ) -> float | None:
        """Normalised (average) monthly amount of all expenses or incomes."""
        return self._sum([(s.monthly_amount, s.currency) for s in self._subs(income, account)], currency)

    def period_total(
        self, currency: str, income: bool, start: date, end: date, account: str | None = None
    ) -> float | None:
        """Actual sum of all due dates in [start, end]."""
        return self._sum(
            [
                (s.amount, s.currency)
                for s in self._subs(income, account)
                for _ in s.occurrences(start, end)
            ],
            currency,
        )

    def open_items(self, end: date, income: bool = False, account: str | None = None) -> list[tuple[Subscription, date]]:
        """Outstanding due dates (incl. overdue) until ``end``."""
        items: list[tuple[Subscription, date]] = []
        for s in self._subs(income, account):
            due = self.next_due(s.subentry_id)
            for _ in range(400):
                if due > end:
                    break
                items.append((s, due))
                due = s.next_after(due)
        return sorted(items, key=lambda x: x[1])

    def open_until(
        self, currency: str, end: date, income: bool = False, account: str | None = None
    ) -> float | None:
        """Sum still outstanding (incl. overdue) until ``end``."""
        return self._sum([(s.amount, s.currency) for s, _ in self.open_items(end, income, account)], currency)

    def payment_info(self, sub: Subscription) -> dict[str, Any]:
        sid = sub.subentry_id
        chf = self.convert(sub.amount, sub.currency, CURRENCY_CHF)
        thb = self.convert(sub.amount, sub.currency, CURRENCY_THB)
        return {
            "subscription_id": sid,
            "name": sub.name,
            "amount": sub.amount,
            "currency": sub.currency,
            "amount_chf": round(chf, 2) if chf is not None else None,
            "amount_thb": round(thb, 2) if thb is not None else None,
            "entry_type": sub.entry_type,
            "interval": sub.interval,
            "category": sub.category,
            "due_date": self.next_due(sid).isoformat(),
            "days_until": self.days_until(sid),
            "last_paid": (lp.isoformat() if (lp := self.last_paid(sid)) else None),
            "auto_advance": sub.auto_advance,
            "mode": sub.mode,
            "mode_label": MODE_LABELS_DE[sub.mode],
            "badge": self.badge(sub),
            "abo": sub.abo,
            "reminders": sub.reminders,
            "estimate": sub.estimate,
            "notes": sub.notes,
            "paid_from": self.source_label(sub.payment_source),
            "payment_source": sub.payment_source,
        }

    def badge(self, sub: Subscription) -> str:
        """Short label for lists: how the entry gets settled."""
        source = self.source_label(sub.payment_source)
        short = source.split(" · ")[-1] if source else None
        if sub.mode == MODE_AUTO:
            text = ("💰 Auto-Eingang" if sub.is_income else "🔄 Auto-Abbuchung") + (f" · {short}" if short else "")
        elif sub.mode == MODE_VARIABLE:
            text = ("🧾 Ø echte Zahlungen" if self.has_real_amount(sub.subentry_id) else "🧾 Schätzung") + (
                f" · {short}" if short else ""
            )
        else:
            text = ("💰 Eingang bestätigen" if sub.is_income else "✋ Manuell") + (f" · {short}" if short else "")
        # automatic entries are silent by default; mark the ones with a heads-up
        return text + " · 🔔" if sub.reminders and sub.mode == MODE_AUTO else text

    # ------------------------------------------------------------- fixed costs
    def fixed_cost_plan(self) -> dict[str, Any]:
        """Plan of all recurring expenses, like a household spreadsheet.

        Items are split into ``monthly`` (monthly or more often) and
        ``yearly`` (quarterly, semiannual, yearly; with their due months).
        Totals per currency: fixed per month, per year, planned vs. paid in
        the current month and year, plus everything converted.
        """
        today = self.today()
        month_start = today.replace(day=1)
        month_end = (month_start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        year_start, year_end = date(today.year, 1, 1), date(today.year, 12, 31)
        items: list[dict[str, Any]] = []
        totals = {
            cur: dict.fromkeys(
                ("monthly", "yearly", "per_month", "per_year", "planned_month",
                 "paid_month", "planned_year", "paid_year"),
                0.0,
            )
            for cur in CURRENCIES
        }
        for sub in self.subscriptions.values():
            if sub.is_income:
                continue
            sid = sub.subentry_id
            next_due = self.next_due(sid)
            year_dates = list(sub.occurrences(year_start, year_end))
            month_dates = [d for d in year_dates if month_start <= d <= month_end]

            def paid(day: date) -> bool:
                # Every due date before next_due is settled (also when paid early).
                return day < next_due  # noqa: B023

            def status(dates: list[date]) -> str:
                if not dates:
                    return "none"
                if all(paid(d) for d in dates):
                    return "paid"
                return "overdue" if any(d < today and not paid(d) for d in dates) else "open"

            is_monthly = MONTHLY_FACTOR[sub.interval] >= 1
            t = totals[sub.currency]
            t["monthly" if is_monthly else "yearly"] += sub.monthly_amount * (1 if is_monthly else 12)
            t["per_month"] += sub.monthly_amount
            t["per_year"] += sub.monthly_amount * 12
            t["planned_month"] += sub.amount * len(month_dates)
            t["paid_month"] += sub.amount * sum(paid(d) for d in month_dates)
            t["planned_year"] += sub.amount * len(year_dates)
            t["paid_year"] += sub.amount * sum(paid(d) for d in year_dates)
            items.append(
                {
                    "subscription_id": sid,
                    "name": sub.name,
                    "group": "monthly" if is_monthly else "yearly",
                    "interval": sub.interval,
                    "amount": sub.amount,
                    "currency": sub.currency,
                    "per_month": round(sub.monthly_amount, 2),
                    "months": sorted({
                        d.month for d in sub.occurrences(
                            self.next_due(sid), self.next_due(sid) + timedelta(days=364)
                        )
                    }),
                    "next_due": self.next_due(sid).isoformat(),
                    "payee": sub.payee or None,
                    "paid_from": self.source_label(sub.payment_source),
                    "category": sub.category,
                    "status": status(month_dates if is_monthly else year_dates),
                    "abo": sub.abo,
                    "mode": sub.mode,
                    "badge": self.badge(sub),
                    "variable": sub.is_variable,
                }
            )
        items.sort(key=lambda i: (i["group"], i["months"][:1] or [13], i["name"].lower()))
        for t in totals.values():
            for key, value in t.items():
                t[key] = round(value, 2)
        converted = {
            cur: {
                key: self._sum([(totals[c][key], c) for c in CURRENCIES], cur)
                for key in ("per_month", "per_year", "planned_month", "paid_month", "planned_year", "paid_year")
            }
            for cur in CURRENCIES
        }
        for conv in converted.values():
            for key, value in conv.items():
                conv[key] = round(value, 2) if value is not None else None
        payees: dict[str, dict[str, float]] = {}
        for item in items:
            if item["payee"]:
                per = payees.setdefault(item["payee"], dict.fromkeys(CURRENCIES, 0.0))
                per[item["currency"]] = round(per[item["currency"]] + item["per_month"], 2)
        month_names = ["", "Jan", "Feb", "März", "April", "Mai", "Juni", "Juli", "Aug", "Sept", "Okt", "Nov", "Dez"]
        icons = {"paid": "✅", "open": "⏳", "overdue": "⚠️", "none": "–"}
        rows: dict[str, list[dict[str, Any]]] = {}
        for cur in CURRENCIES:
            for grp in ("yearly", "monthly"):
                rows[f"{cur.lower()}_{grp}"] = [
                    {
                        "month": ", ".join(month_names[mo] for mo in i["months"]),
                        "sort": (i["months"] or [13])[0],
                        "name": i["name"],
                        "amount": i["amount"],
                        "to": i["payee"] or i["paid_from"] or "–",
                        "status": icons[i["status"]],
                    }
                    for i in items
                    if i["currency"] == cur and i["group"] == grp
                ]
        return {
            "month": today.strftime("%Y-%m"),
            **rows,
            "year": today.year,
            "items": items,
            "payees": payees,
            "totals": totals,
            "converted": converted,
        }

    # ------------------------------------------------------------ feedback
    @property
    def last_saved(self) -> dict[str, str] | None:
        """What the dashboard form saved last (survives the reload after a new subscription)."""
        return self.hass.data.get(f"{DOMAIN}_last_saved")

    def note_saved(self, text: str) -> None:
        self.hass.data[f"{DOMAIN}_last_saved"] = {
            "text": text, "time": dt_util.now().strftime("%d.%m.%Y %H:%M"),
        }
        self.signal()

    # ------------------------------------------------------- month overview
    def budget_used_percent(self, currency: str | None, target: str) -> float | None:
        """Planned use of the monthly budget (fixed costs due + variable spending).

        ``currency`` None = both currencies converted into ``target``.
        """
        if currency is not None:
            return self.month_overview(currency)["used_percent"]
        used = budget = 0.0
        for cur in (CURRENCY_CHF, CURRENCY_THB):
            ov = self.month_overview(cur)
            u = self.convert(ov["fixed_planned"] + ov["variable"], cur, target)
            b = self.convert(ov["budget"] or 0, cur, target)
            if u is None or b is None:
                return None
            used += u
            budget += b
        return round(used / budget * 100, 1) if budget else None

    def month_overview(self, currency: str) -> dict[str, Any]:
        """This month in one currency: fixed costs, variable spending, what is left.

        Fixed costs are all recurring expenses due this month (planned vs.
        paid). Variable spending is every other booked expense (no transfers
        or corrections). "free" is the monthly budget minus both. One-off
        expenses ("special") are listed separately and never use the budget.
        """
        today = self.today()
        start = today.replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        fixed_planned = fixed_paid = 0.0
        month = [
            t for t in self.transactions
            if t.currency == currency
            and t.entry_type == TYPE_EXPENSE
            and start <= t.date <= end
            and t.category not in NON_BUDGET_CATEGORIES
        ]
        by_hand: set[str] = set()  # fixed costs booked by hand: already in fixed_planned
        for sub in self.subscriptions.values():
            if sub.is_income or sub.currency != currency:
                continue
            next_due = self.next_due(sub.subentry_id)
            days = list(sub.occurrences(start, end))
            done = sum(1 for day in days if day < next_due)
            if not sub.is_variable:
                fixed_planned += len(days) * sub.amount
                fixed_paid += done * sub.amount
                linked = sum(1 for t in month if t.subscription_id == sub.subentry_id)
                same = [
                    t.id for t in month
                    if abs(t.amount - sub.amount) < 0.005
                    and (best := self._best_match(t)) and best.subentry_id == sub.subentry_id
                ]
                by_hand.update(same[: max(len(days) - linked, 0)])
                continue
            # Estimated entry: real linked bookings this month (one bill or
            # many purchases) replace the estimate once they exist.
            real = [
                paid for t in self.transactions
                if t.subscription_id == sub.subentry_id and start <= t.date <= end
                and (paid := t.amount_in(currency)) is not None
            ]
            # The running month plans at least the estimate/average, also when
            # ticked off early (food is ticked on the 1st and filled all month).
            spent = sum(real)
            planned = max(spent, len(days) * sub.amount)
            fixed_planned += planned
            fixed_paid += spent if real else done * sub.amount
        variable: dict[str, float] = {}
        for t in month:
            # payments of an entry deleted since then are normal spending
            if t.subscription_id not in self.subscriptions and not t.special and t.id not in by_hand:
                variable[t.category] = variable.get(t.category, 0.0) + t.amount
        variable_total = sum(variable.values())
        special = sorted((t for t in month if t.special), key=lambda t: (t.date, t.id), reverse=True)
        budget = self.budget(currency)
        # what the budget leaves for everyday spending once the fixed costs are covered
        everyday = round(budget - fixed_planned, 2) if budget else None
        days_left = (end - today).days + 1
        free = round(budget - fixed_planned - variable_total, 2) if budget else None
        cat_budgets = self.category_budgets(currency)
        categories = []
        for cat in sorted(set(variable) | set(cat_budgets), key=lambda c: -variable.get(c, 0.0)):
            spent = round(variable.get(cat, 0.0), 2)
            cbud = cat_budgets.get(cat)
            categories.append(
                {
                    "category": cat,
                    "label": CATEGORY_LABELS_DE.get(cat, cat),
                    "spent": spent,
                    "budget": cbud,
                    "remaining": round(cbud - spent, 2) if cbud else None,
                    "percent": round(spent / cbud * 100, 1) if cbud else None,
                }
            )
        return {
            "currency": currency,
            "month": start.strftime("%Y-%m"),
            "budget": budget,
            "budget_auto": self.budget_is_auto(currency),
            "fixed_planned": round(fixed_planned, 2),
            "fixed_paid": round(fixed_paid, 2),
            "fixed_open": round(fixed_planned - fixed_paid, 2),
            "fixed_percent": round(fixed_paid / fixed_planned * 100, 1) if fixed_planned else None,
            "variable": round(variable_total, 2),
            "everyday_budget": everyday,
            "everyday_percent": round(variable_total / everyday * 100, 1) if everyday and everyday > 0 else None,
            "special": round(sum(t.amount for t in special), 2),
            "special_items": [
                {
                    "date": t.date.isoformat(),
                    "text": t.description or CATEGORY_LABELS_DE.get(t.category, t.category),
                    "amount": t.amount,
                }
                for t in special
            ],
            "used_percent": round((fixed_planned + variable_total) / budget * 100, 1) if budget else None,
            "free": free,
            "days_left": days_left,
            "free_per_day": round(free / days_left, 2) if free is not None else None,
            "categories": categories,
        }

    # ------------------------------------------------------------------ export
    def export_data(self) -> dict[str, str]:
        """All data as file name -> content (CSV for Excel with ';', plus JSON)."""

        def table(header: list[str], rows: list[list[Any]]) -> str:
            buf = io.StringIO()
            writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
            writer.writerow(header)
            writer.writerows(rows)
            # BOM so Excel opens umlauts correctly
            return "\ufeff" + buf.getvalue()

        def num(x: float | None) -> str:
            return "" if x is None else f"{x:.2f}"

        txs = sorted(self.transactions, key=lambda t: (t.date, t.id))
        bookings = table(
            ["Datum", "Text", "Kategorie", "Konto", "Karte", "Art", "Betrag", "Währung", "Original",
             "Sonderausgabe"],
            [
                [
                    info["date"], info["text"], CATEGORY_LABELS_DE.get(t.category, t.category),
                    info["account"] or "", info["card"] or "",
                    "Einnahme" if t.entry_type == TYPE_INCOME else "Ausgabe",
                    num(t.signed), t.currency, info.get("original", ""),
                    "ja" if t.special else "",
                ]
                for t in txs
                for info in [self.transaction_info(t)]
            ],
        )
        plan = self.fixed_cost_plan()
        fixed = table(
            ["Posten", "Gruppe", "Intervall", "Betrag", "Währung", "Pro Monat", "Monate",
             "Nächste Fälligkeit", "An", "Von", "Kategorie", "Status"],
            [
                [
                    i["name"], "monatlich" if i["group"] == "monthly" else "jährlich", i["interval"],
                    num(i["amount"]), i["currency"], num(i["per_month"]),
                    ",".join(str(mo) for mo in i["months"]), i["next_due"], i["payee"] or "",
                    i["paid_from"] or "", CATEGORY_LABELS_DE.get(i["category"], i["category"]), i["status"],
                ]
                for i in plan["items"]
            ],
        )
        accounts = table(
            ["Bank", "Konto", "Währung", "Kontostand"],
            [
                [self.banks[a.bank_id].name if a.bank_id in self.banks else "", a.name, a.currency,
                 num(self.balance(aid))]
                for aid, a in self.accounts.items()
            ],
        )
        raw = {
            "exported": dt_util.now().isoformat(),
            "budgets": self.budgets,
            "accounts": [
                {"id": aid, "bank": self.banks[a.bank_id].name if a.bank_id in self.banks else None,
                 "name": a.name, "currency": a.currency, "balance": self.balance(aid)}
                for aid, a in self.accounts.items()
            ],
            "cards": [{"id": cid, "name": c.name} for cid, c in self.cards.items()],
            "subscriptions": plan["items"],
            "schedule": self._state,
            "transactions": [t.as_dict() for t in txs],
        }
        return {
            "buchungen.csv": bookings,
            "fixkosten.csv": fixed,
            "konten.csv": accounts,
            "daten.json": json.dumps(raw, ensure_ascii=False, indent=2, default=str),
        }

    async def async_export(self) -> dict[str, Any]:
        """Write the export to /config/subbudget_exports and return download links.

        The folder is not public; links are signed and valid for one hour.
        """
        from .export import LINK_VALID, export_folder, signed_link, write_files

        files = self.export_data()
        names = await self.hass.async_add_executor_job(
            write_files, self.hass, files, self.today().isoformat()
        )
        links = {name.split("-", 4)[-1]: signed_link(self.hass, name) for name in names}
        hours = int(LINK_VALID.total_seconds() // 3600)
        persistent_notification.async_create(
            self.hass,
            "Export fertig. Zum Herunterladen anklicken:\n\n"
            + "\n".join(f"- [{name}]({url})" for name, url in links.items())
            + f"\n\nDie Links gelten {hours} Stunde. Danach einfach neu exportieren."
            + "\nDie Dateien liegen in /config/subbudget_exports (nicht öffentlich).",
            title="SubBudget Export",
            notification_id=f"{DOMAIN}_export",
        )
        return {"folder": str(export_folder(self.hass)), "files": links}

    # -------------------------------------------------------------- scheduled
    async def async_midnight(self, now: datetime | None = None) -> None:
        if self._roll_forward():
            await self._async_save()
        self.signal()

    async def async_daily_check(self, now: datetime | None = None) -> None:
        """Send reminders for upcoming / due / overdue payments."""
        if self._roll_forward():
            await self._async_save()
        for sub in self.upcoming():
            if self.should_remind(sub):
                await self._async_remind(sub, self.days_until(sub.subentry_id), self._booked_today(sub))
        self.signal()

    def should_remind(self, sub: Subscription) -> bool:
        """Reminder rules per mode.

        - automatic: only when switched on, and then a single note X days before
          (or, with 0, on the day it was booked); no nagging afterwards
        - manual / variable: X days before (0 = not before), on the due day and
          daily while overdue
        """
        if not sub.reminders:
            return False
        days = self.days_until(sub.subentry_id)
        if sub.mode == MODE_AUTO:
            return self._booked_today(sub) if sub.reminder_days == 0 else days == sub.reminder_days
        return days == sub.reminder_days or days <= 0

    def _booked_today(self, sub: Subscription) -> bool:
        """Automatic entry that went through today (it is booked at midnight)."""
        return sub.mode == MODE_AUTO and self.last_paid(sub.subentry_id) == self.today()

    async def _async_remind(self, sub: Subscription, days: int, booked_today: bool = False) -> None:
        info = self.payment_info(sub)
        due = self.next_due(sub.subentry_id)
        if days > 0:
            when = f"in {days} Tag{'en' if days != 1 else ''}"
        elif days == 0:
            when = "heute"
        else:
            when = f"überfällig seit {-days} Tag{'en' if days != -1 else ''}"

        other = CURRENCY_THB if sub.currency == CURRENCY_CHF else CURRENCY_CHF
        converted = info[f"amount_{other.lower()}"]
        extra = f" (≈ {converted:,.2f} {other})" if converted is not None else ""
        source = self.source_label(sub.payment_source)
        if booked_today:
            via = f" ({source})" if source else ""
            if sub.is_income:
                message = f"{sub.name}: {sub.amount:,.2f} {sub.currency}{extra} ist heute automatisch eingegangen{via}."
                title = "ℹ️ Eingang verbucht"
            else:
                message = f"{sub.name}: {sub.amount:,.2f} {sub.currency}{extra} wurde heute automatisch abgebucht{via}."
                title = "ℹ️ Automatisch abgebucht"
        elif sub.mode == MODE_AUTO:
            via = f" von {source}" if source else ""
            if sub.is_income:
                message = f"{sub.name}: {sub.amount:,.2f} {sub.currency}{extra} kommt am {due:%d.%m.%Y} automatisch rein{via} – {when}."
                title = "ℹ️ Eingang kommt automatisch"
            else:
                message = f"{sub.name}: {sub.amount:,.2f} {sub.currency}{extra} wird am {due:%d.%m.%Y} automatisch abgebucht{via} – {when}."
                title = "ℹ️ Automatische Abbuchung"
        elif sub.mode == MODE_VARIABLE:
            known = "Ø" if self.has_real_amount(sub.subentry_id) else "Schätzung"
            message = (
                f"{sub.name}: Rechnung prüfen, Betrag erfassen und bezahlen – fällig am {due:%d.%m.%Y}, {when} "
                f"({known} ≈ {sub.amount:,.2f} {sub.currency}). Danach in „Zu erledigen“ abhaken."
            )
            title = "💰 Eingang prüfen" if sub.is_income else "🧾 Rechnung prüfen"
        elif sub.is_income:
            message = (
                f"{sub.name}: {sub.amount:,.2f} {sub.currency}{extra} "
                f"Eingang erwartet am {due:%d.%m.%Y} – {when}."
            )
            title = "💰 Einnahme erwartet"
        else:
            message = (
                f"{sub.name}: {sub.amount:,.2f} {sub.currency}{extra} "
                f"fällig am {due:%d.%m.%Y} – {when}."
            )
            title = "💸 Zahlungserinnerung"

        self.hass.bus.async_fire(EVENT_PAYMENT_DUE, {**info, "message": message})

        if self.entry.options.get(CONF_PERSISTENT, True):
            persistent_notification.async_create(
                self.hass,
                message,
                title=title,
                notification_id=f"{DOMAIN}_{sub.subentry_id}",
            )

        await self.async_notify(title, message)

    async def async_notify(self, title: str, message: str) -> int:
        """Send to every configured target; notify entities (e.g. ntfy) and legacy notify actions.

        Returns the number of targets reached.
        """
        raw = self.entry.options.get(CONF_NOTIFY_ACTION) or ""
        sent = 0
        for target in (t.strip() for t in raw.split(",")):
            if not target:
                continue
            domain, _, service = target.partition(".")
            if self.hass.states.get(target) is not None:
                # notify entity (ntfy, mobile app entities, ...): notify.send_message
                await self.hass.services.async_call(
                    "notify",
                    "send_message",
                    {"title": title, "message": message},
                    target={"entity_id": target},
                    blocking=False,
                )
            elif self.hass.services.has_service(domain, service):
                await self.hass.services.async_call(
                    domain, service, {"title": title, "message": message}, blocking=False
                )
            else:
                _LOGGER.warning("Notify target %s not found", target)
                continue
            sent += 1
        return sent

    async def async_test_notify(self) -> None:
        sent = await self.async_notify(
            "🔔 SubBudget Test", "Testnachricht: So sehen die Zahlungserinnerungen aus."
        )
        self.note_saved(
            f"Testnachricht an {sent} Ziel(e) gesendet."
            if sent
            else "Kein Benachrichtigungs-Ziel eingestellt (Integration → Konfigurieren)."
        )


    # ---------------------------------------------------------- dashboard form
    def draft_source(self) -> str | None:
        source = self.draft.get("source")
        if source in self.accounts or source in self.cards:
            return source
        # default: first account
        return next(iter(self.accounts), None)

    RECENT_NONE = "– Vorlage wählen –"

    def recent_descriptions(self, limit: int = 30) -> dict[str, Transaction | None]:
        """Booking texts used before (newest first), plus names of the fixed costs.

        Picking one in the form reuses the exact text, so the same payee
        always gets the same description.
        """
        seen: dict[str, Transaction | None] = {}
        keys: set[str] = set()
        for t in sorted(self.transactions, key=lambda t: (t.date, t.id), reverse=True):
            text = (t.description or "").strip()
            if not text or t.transfer_id or t.category in NON_BUDGET_CATEGORIES or text.casefold() in keys:
                continue
            keys.add(text.casefold())
            seen[text] = t
            if len(seen) >= limit:
                break
        for sub in sorted(self.subscriptions.values(), key=lambda s: s.name.casefold()):
            if sub.name.casefold() not in keys:
                keys.add(sub.name.casefold())
                seen[sub.name] = None
        return seen

    def use_recent(self, text: str) -> None:
        """Fill the form from an earlier booking text (description, category, type, account)."""
        recent = self.recent_descriptions()
        if text not in recent:
            return
        self.draft["description"] = text
        tx = recent[text]
        sub = next((s for s in self.subscriptions.values() if s.name == text), None)
        if tx is not None:
            self.draft.update(category=tx.category, entry_type=tx.entry_type, source=tx.card_id or tx.account_id)
        elif sub is not None:
            self.draft.update(category=sub.category, entry_type=sub.entry_type)
            if sub.payment_source:
                self.draft["source"] = sub.payment_source
        self.signal()

    def set_draft(self, key: str, value: Any) -> None:
        if key == "mode" and value != self.draft.get("mode"):
            # Reminder lead time falls back to the new mode's default (auto: none).
            self.draft.pop("reminder_days", None)
        self.draft[key] = value
        self.signal()

    def _require_draft(self, *keys: str) -> None:
        missing = [k for k in keys if not self.draft.get(k)]
        if missing:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="form_incomplete",
                translation_placeholders={"fields": ", ".join(missing)},
            )

    async def async_submit_booking(self) -> Transaction:
        """Book the dashboard form, then clear amount and description."""
        source = self.draft_source()
        self.draft["source"] = source
        self._require_draft("source", "amount")
        tx = await self.async_add_transaction(
            source,
            float(self.draft["amount"]),
            entry_type=self.draft.get("entry_type", TYPE_EXPENSE),
            day=self.draft.get("date"),
            category=self.draft.get("category", "other"),
            description=self.draft.get("description", ""),
            currency=self.draft.get("currency"),
            special=bool(self.draft.get("special")),
        )
        for key in ("amount", "description", "date", "edit", "special"):
            self.draft.pop(key, None)
        info = self.transaction_info(tx)
        self.note_saved(
            f"{'⭐ Sonderausgabe' if tx.special else 'Buchung'}: {info['text']}, {fmt_money(tx.amount)} {tx.currency}"
            f" ({info['via']}, {tx.date.strftime('%d.%m.%Y')})"
        )
        return tx

    def draft_bill(self, card_id: str) -> float | None:
        """Bill amount typed into the dashboard form for this card (or a card on the same bill)."""
        source = self.draft.get("source")
        if source in self.cards and self.card_root(source) == self.card_root(card_id) and self.draft.get("amount"):
            return float(self.draft["amount"])
        return None

    async def async_submit_settlement(self) -> dict[str, Any]:
        """Book the card bill from the dashboard form (Konto / Karte = card, Betrag = bill)."""
        source = self.draft.get("source")
        if source not in self.cards:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="not_a_card",
                translation_placeholders={"value": self.source_label(source) or "–"},
            )
        self._require_draft("amount")
        info = await self.async_settle_card(source, float(self.draft["amount"]), self.draft.get("date"))
        for key in ("amount", "description", "date", "edit", "special"):
            self.draft.pop(key, None)
        cur = info["currency"]
        text = (
            f"Kartenabrechnung {info['card']}: Rechnung {fmt_money(info['bill'])} {cur},"
            f" erfasst {fmt_money(info['recorded'])} {cur}"
        )
        if info["difference_booked"]:
            text += f", Differenz {fmt_money(info['difference_booked'])} {cur} als Ausgabe gebucht"
        elif info["stays_open"]:
            text += f", {fmt_money(info['stays_open'])} {cur} bleiben für die nächste Rechnung offen"
        else:
            text += ", stimmt genau ✅"
        self.note_saved(text)
        return info

    def draft_target(self) -> str | None:
        """Target account of a transfer in the dashboard form (default: first other account)."""
        target = self.draft.get("transfer_to")
        if target in self.accounts:
            return target
        source = self.draft_source()
        return next((a for a in self.accounts if a != source), None)

    async def async_submit_transfer(self) -> tuple[Transaction, Transaction]:
        """Book a transfer between two own accounts from the dashboard form."""
        source = self.draft_source()
        if source not in self.accounts:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="not_an_account",
                translation_placeholders={"value": self.source_label(source) or "–"},
            )
        target = self.draft_target()
        if target is None or target == source:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="same_account")
        self.draft.update(source=source, transfer_to=target)
        self._require_draft("amount")
        received = None
        if self.accounts[source].currency != self.accounts[target].currency and self.draft.get("received"):
            received = float(self.draft["received"])
        out, inc = await self.async_add_transfer(
            source,
            target,
            float(self.draft["amount"]),
            received=received,
            day=self.draft.get("date"),
            description=self.draft.get("description", ""),
        )
        for key in ("amount", "received", "description", "date", "edit", "special"):
            self.draft.pop(key, None)
        text = (
            f"Umbuchung {self.source_label(source)} → {self.source_label(target)}:"
            f" {fmt_money(out.amount)} {out.currency}"
        )
        if inc.currency != out.currency:
            text += f" = {fmt_money(inc.amount)} {inc.currency}"
        self.note_saved(f"{text} ({out.date.strftime('%d.%m.%Y')})")
        return out, inc

    def submit_subscription_data(self) -> tuple[str, dict[str, Any]]:
        """Subentry title/data for a subscription from the dashboard form."""
        source = self.draft_source()
        self.draft["source"] = source
        self._require_draft("description", "amount")
        self._check_duplicate(self.draft["description"].strip(), float(self.draft["amount"]))
        data: dict[str, Any] = {
            "entry_type": self.draft.get("entry_type", TYPE_EXPENSE),
            "amount": float(self.draft["amount"]),
            "currency": self.source_currency(source) or CURRENCY_CHF,
            "interval": self.draft.get("interval", "monthly"),
            "start_date": (self.draft.get("date") or self.today()).isoformat(),
            "category": self.draft.get("category", "other"),
            "mode": self.draft_mode(),
            "reminder_days": 0,
        }
        data["auto_advance"] = data["mode"] == MODE_AUTO  # for older versions
        self._apply_form_flags(data)
        if source:
            data["payment_source"] = source
        return self.draft["description"].strip(), data

    def draft_mode(self) -> str:
        mode = self.draft.get("mode")
        return mode if mode in MODES else MODE_AUTO

    def draft_reminder_days(self) -> int:
        """Reminder field of the form: -1 off, 0 on the due day, n days before.

        Unset = default of the chosen mode (automatic: off, otherwise on the due day).
        """
        days = self.draft.get("reminder_days")
        if days is None:
            return REMINDER_OFF if self.draft_mode() == MODE_AUTO else 0
        return int(days)

    def _apply_form_flags(self, data: dict[str, Any], mode_changed: bool = False) -> None:
        """Reminders (-1 = off, 0 = on the due day) and the Abo flag from the dashboard form.

        A new mode without an explicit lead time gets that mode's default.
        """
        if self.draft.get("reminder_days") is not None or "reminders" not in data or mode_changed:
            days = self.draft_reminder_days()
            data["reminders"] = days >= 0
            if days >= 0:
                data["reminder_days"] = days

    def _check_duplicate(self, name: str, amount: float, exclude: str | None = None) -> None:
        """Refuse a subscription that already exists (same name, or nearly same name and amount)."""
        key = name.casefold()
        for sub in self.subscriptions.values():
            if sub.subentry_id == exclude:
                continue
            other = sub.name.casefold()
            similar = SequenceMatcher(None, key, other).ratio() >= 0.8 and abs(sub.amount - amount) < 0.005
            if other == key or similar:
                raise ServiceValidationError(
                    f"Abo „{sub.name}“ gibt es schon ({fmt_money(sub.amount)} {sub.currency}, "
                    f"nächste Fälligkeit {self.next_due(sub.subentry_id):%d.%m.%Y}). "
                    "Nicht nochmal gespeichert."
                )

    async def async_submit_budget(self) -> None:
        currency = self.draft.get("budget_currency", CURRENCY_CHF)
        # The overall budget per currency has its own number entity; the form
        # only sets category budgets (same fallback as the select entity).
        category = self.draft.get("budget_category")
        if category not in EXPENSE_CATEGORIES:
            category = EXPENSE_CATEGORIES[0]
        amount = float(self.draft.get("budget_amount") or 0)
        await self.async_set_budget(currency, amount, category)
        label = CATEGORY_LABELS_DE.get(category, category)
        self.note_saved(
            f"Budget {label}: {fmt_money(amount, 0)} {currency} pro Monat"
            if amount else f"Budget {label} ({currency}) entfernt"
        )

    def view_bounds(self) -> tuple[date, date]:
        """First and last day of the month shown in the booking list."""
        today = self.today()
        if self.view_month:
            year, month = (int(p) for p in self.view_month.split("-"))
            start = date(year, month, 1)
        else:
            start = today.replace(day=1)
        nxt = (start + timedelta(days=32)).replace(day=1)
        return start, nxt - timedelta(days=1)

    def view_transactions(self) -> list[Transaction]:
        """Bookings of the booking list: picked month and (optionally) account or card, newest first."""
        src = self.view_source
        if src not in self.accounts and src not in self.cards:
            src = None
        return [
            t for t in self.transactions_between(*self.view_bounds())
            if src is None or t.card_id == src or self.effective_account(t) == src
        ]

    def booking_months(self) -> list[str]:
        """Months with bookings, newest first, excluding the current one."""
        current = self.today().strftime("%Y-%m")
        months = {t.date.strftime("%Y-%m") for t in self.transactions}
        months.discard(current)
        return sorted(months, reverse=True)[:24]

    # ------------------------------------------------- confirm a payment
    def open_payments(self) -> list[Subscription]:
        """Manual / variable entries to act on: due until month end (or within 7 days), incl. overdue."""
        today = self.today()
        nxt = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
        horizon = max(nxt - timedelta(days=1), today + timedelta(days=DUE_SOON_DAYS))
        return [
            sub for sub in self.upcoming()
            if sub.needs_action and self.next_due(sub.subentry_id) <= horizon
        ]

    def pay_choices(self) -> dict[str, str]:
        """Label -> subscription id for the "Zahlung bestätigen" select."""
        choices: dict[str, str] = {self.EDIT_NEW: ""}
        for sub in self.open_payments():
            due = self.next_due(sub.subentry_id)
            approx = "≈ " if sub.is_variable else ""
            choices[f"{sub.name} · {approx}{fmt_money(sub.amount)} {sub.currency} · fällig {due:%d.%m.}"] = sub.subentry_id
        return choices

    def pay_label(self) -> str:
        sid = self.draft.get("pay") or ""
        return next((label for label, value in self.pay_choices().items() if value == sid), self.EDIT_NEW)

    def select_pay(self, label: str) -> None:
        """Pick an open payment: the amount field gets the expected amount to check and correct."""
        sid = self.pay_choices().get(label, "")
        for key in ("amount", "date", "edit", "pay_source"):
            self.draft.pop(key, None)
        self.draft["pay"] = sid or None
        if sid:
            self.draft["amount"] = self.subscriptions[sid].amount
            self.draft["date"] = self.today()
        self.signal()

    def draft_pay_source(self) -> str | None:
        """Account/card for the chosen payment: picked in the form, else the one stored with the entry."""
        sub = self.subscriptions.get(self.draft.get("pay") or "")
        if sub is None:
            return None
        for source in (self.draft.get("pay_source"), sub.payment_source):
            if source in self.accounts or source in self.cards:
                return source
        return None

    async def async_submit_payment(self) -> None:
        """Tick off the chosen payment and book amount and account from the form (as corrected)."""
        sid = self.draft.get("pay")
        if not sid or sid not in self.subscriptions:
            raise ServiceValidationError("Bitte zuerst eine offene Zahlung auswählen.")
        self._require_draft("amount")
        amount = float(self.draft["amount"])
        day = self.draft.get("date") or self.today()
        sub = self.subscriptions[sid]
        source = self.draft_pay_source()
        # only a different account overrides the entry
        await self.async_mark_paid(
            sid, amount=amount, day=day, source=source if source != sub.payment_source else None
        )
        for key in ("pay", "amount", "date", "pay_source"):
            self.draft.pop(key, None)
        self.note_saved(
            f"Bezahlt: {sub.name}, {fmt_money(amount)} {sub.currency}"
            f" ({self.source_label(source) or sub.currency}, {day:%d.%m.%Y})"
        )
        self.signal()

    # ------------------------------------------------- edit from the dashboard
    EDIT_NEW = "– nichts gewählt –"
    _FORM_KEYS = (
        "description", "amount", "date", "entry_type", "category", "interval", "currency", "source", "reminder_days",
        "mode", "special",
    )

    def edit_choices(self, kind: str | None = None) -> dict[str, str]:
        """Label -> target ("sub:<id>" / "tx:<id>") for the edit selects (kind "sub", "tx" or both)."""
        choices: dict[str, str] = {self.EDIT_NEW: ""}
        if kind == "tx":
            return {**choices, **self._tx_choices()}
        for sub in sorted(self.subscriptions.values(), key=lambda s: s.name.casefold()):
            label = f"🔁 {sub.name} · {fmt_money(sub.amount)} {sub.currency}"
            while label in choices:
                label += " "
            choices[label] = f"sub:{sub.subentry_id}"
        if kind == "sub":
            return choices
        return {**choices, **self._tx_choices()}

    def _tx_choices(self) -> dict[str, str]:
        choices: dict[str, str] = {}
        txs = [t for t in self.view_transactions() if t.category != "adjustment"]
        for t in sorted(txs, key=lambda t: (t.date, t.id), reverse=True)[:60]:
            text = t.description or CATEGORY_LABELS_DE.get(t.category, t.category)
            label = f"{'⭐' if t.special else '📒'} {t.date:%d.%m.} {text} · {fmt_money(t.amount)} {t.currency}"
            while label in choices:
                label += " "
            choices[label] = f"tx:{t.id}"
        return choices

    def edit_label(self, kind: str | None = None) -> str:
        target = self.draft.get("edit") or ""
        for label, value in self.edit_choices(kind).items():
            if value and value == target:
                return label
        return self.EDIT_NEW

    def _edit_target(self) -> tuple[str, Any]:
        target = self.draft.get("edit") or ""
        kind, _, ident = target.partition(":")
        if kind == "sub" and ident in self.subscriptions:
            return kind, self.subscriptions[ident]
        if kind == "tx":
            tx = next((t for t in self.transactions if t.id == ident), None)
            if tx is not None:
                return kind, tx
        raise ServiceValidationError("Bitte zuerst einen Posten (Tab Fixkosten) oder eine Buchung (Tab Budget & Erfassung, oben rechts) auswählen.")

    def select_edit(self, label: str, kind: str | None = None) -> None:
        """Load the chosen subscription/booking into the form fields."""
        target = self.edit_choices(kind).get(label, "")
        for key in self._FORM_KEYS:
            self.draft.pop(key, None)
        self.draft["edit"] = target or None
        kind, _, ident = target.partition(":")
        if kind == "sub":
            sub = self.subscriptions[ident]
            self.draft.update(
                description=sub.name,
                amount=sub.estimate if sub.estimate is not None else sub.amount,
                date=self.next_due(ident),
                entry_type=sub.entry_type, category=sub.category, interval=sub.interval,
                source=sub.payment_source,
                reminder_days=sub.reminder_days if sub.reminders else REMINDER_OFF,
                mode=sub.mode,
            )
        elif kind == "tx":
            tx = next(t for t in self.transactions if t.id == ident)
            self.draft.update(
                description=tx.description,
                amount=tx.original_amount if tx.original_currency else tx.amount,
                currency=tx.original_currency, date=tx.date, entry_type=tx.entry_type,
                category=tx.category, source=tx.card_id or tx.account_id, special=tx.special,
            )
        self.signal()

    def _clear_edit(self) -> None:
        for key in (*self._FORM_KEYS, "edit"):
            self.draft.pop(key, None)

    async def async_save_edit(self) -> None:
        """Write the form back into the chosen subscription or booking."""
        kind, item = self._edit_target()
        self._require_draft("amount")
        amount = float(self.draft["amount"])
        if kind == "sub":
            await self._async_save_sub(item, amount)
            return
        if item.transfer_id:
            raise ServiceValidationError("Überweisungen kann man nur löschen und neu erfassen.")
        special = bool(self.draft.get("special", item.special))
        if self.draft.get("entry_type", item.entry_type) != TYPE_EXPENSE:
            special = False
        source = self.draft_source() or item.card_id or item.account_id
        account_id, card_id = self.resolve_source(source)
        acc_cur = self.accounts[account_id].currency
        currency = self.draft.get("currency")
        original_amount = original_currency = None
        if currency and currency != acc_cur:
            converted = self.convert(amount, currency, acc_cur)
            if converted is None:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_rate")
            original_amount, original_currency, amount = amount, currency, converted
        self._set_special(item, special)  # refuses fixed costs before anything is changed
        item.date = self.draft.get("date") or item.date
        item.amount = round(amount, 2)
        item.currency = acc_cur
        item.entry_type = self.draft.get("entry_type", item.entry_type)
        item.account_id, item.card_id = account_id, card_id
        item.category = self.draft.get("category", item.category)
        item.description = (self.draft.get("description") or "").strip()
        item.original_amount, item.original_currency = original_amount, original_currency
        item.estimated = False  # corrected by hand: now the real amount
        self._link_booking(item)
        self._refresh_variable()
        self._clear_edit()
        await self._async_save()
        info = self.transaction_info(item)
        self.note_saved(
            f"Buchung geändert: {info['text']}, {fmt_money(item.amount)} {item.currency}"
            f" ({info['via']}, {item.date:%d.%m.%Y})"
        )

    async def _async_save_sub(self, sub: Subscription, amount: float) -> None:
        name = (self.draft.get("description") or "").strip() or sub.name
        self._check_duplicate(name, amount, exclude=sub.subentry_id)
        subentry = self.entry.subentries[sub.subentry_id]
        data = dict(subentry.data)
        source = self.draft.get("source")
        if source in self.accounts or source in self.cards:
            data["payment_source"] = source
            data["currency"] = self.source_currency(source) or data["currency"]
        data.update(
            amount=amount,
            entry_type=self.draft.get("entry_type", sub.entry_type),
            category=self.draft.get("category", sub.category),
            interval=self.draft.get("interval", sub.interval),
            mode=self.draft.get("mode") if self.draft.get("mode") in MODES else sub.mode,
        )
        data["auto_advance"] = data["mode"] == MODE_AUTO  # for older versions
        # 0 = no reminders, otherwise "X days before" (+ on the due day and when overdue)
        self._apply_form_flags(data, mode_changed=data["mode"] != sub.mode)
        due = self.draft.get("date")
        current_due = self.next_due(sub.subentry_id)
        # A new date means: the schedule starts again from there.
        if due and due != current_due:
            data["start_date"] = due.isoformat()
        else:
            due = current_due
        self._clear_edit()
        self.note_saved(
            f"Abo geändert: {name}, {fmt_money(amount)} {data['currency']}"
            f" {INTERVAL_LABELS_DE.get(data['interval'], data['interval'])}, nächste Fälligkeit {due:%d.%m.%Y}"
        )
        self.hass.config_entries.async_update_subentry(self.entry, subentry, data=data, title=name)

    async def async_delete_edit(self) -> None:
        """Delete the chosen subscription or booking."""
        kind, item = self._edit_target()
        self._clear_edit()
        if kind == "sub":
            self.note_saved(f"Abo gelöscht: {item.name}, {fmt_money(item.amount)} {item.currency}")
            self.hass.config_entries.async_remove_subentry(self.entry, item.subentry_id)
            return
        text = item.description or CATEGORY_LABELS_DE.get(item.category, item.category)
        await self.async_delete_transaction(item.id)
        self.note_saved(f"Buchung gelöscht: {text}, {fmt_money(item.amount)} {item.currency} ({item.date:%d.%m.%Y})")
