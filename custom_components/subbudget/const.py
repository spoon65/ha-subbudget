"""Constants for the SubBudget integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "subbudget"
SUBENTRY_TYPE: Final = "subscription"
SUBENTRY_BANK: Final = "bank"
SUBENTRY_ACCOUNT: Final = "account"
SUBENTRY_CARD: Final = "card"

CURRENCY_CHF: Final = "CHF"
CURRENCY_THB: Final = "THB"
CURRENCIES: Final = [CURRENCY_CHF, CURRENCY_THB]

# Hub settings (stored in entry.options)
CONF_REMINDER_TIME: Final = "reminder_time"
CONF_NOTIFY_ACTION: Final = "notify_action"
CONF_PERSISTENT: Final = "persistent_notification"
CONF_MANUAL_RATE: Final = "manual_rate"
CONF_BASE_CURRENCY: Final = "base_currency"
CONF_RATE_ENTITY: Final = "rate_entity"

# Wise CHF->THB REST sensor (THB per 1 CHF)
DEFAULT_RATE_ENTITY: Final = "sensor.chf_thb_kurs"

# Bank / account / card fields (stored in subentry.data)
CONF_BANK: Final = "bank_id"
CONF_ACCOUNT: Final = "account_id"
CONF_OPENING_BALANCE: Final = "opening_balance"
CONF_CREDIT_LIMIT: Final = "credit_limit"
# Credit card with its own balance: purchases add up on the card and the
# settlement account is only charged when the monthly bill is booked.
CONF_OWN_BALANCE: Final = "own_balance"
# Card billed together with another card (e.g. a virtual card on the same bill)
CONF_SETTLE_WITH: Final = "settle_with"

DEFAULT_REMINDER_TIME: Final = "09:00:00"

# Subscription fields (stored in subentry.data)
CONF_AMOUNT: Final = "amount"
CONF_CURRENCY: Final = "currency"
CONF_INTERVAL: Final = "interval"
CONF_PAYEE: Final = "payee"
CONF_START_DATE: Final = "start_date"
CONF_CATEGORY: Final = "category"
CONF_REMINDER_DAYS: Final = "reminder_days"
CONF_AUTO_ADVANCE: Final = "auto_advance"
CONF_NOTES: Final = "notes"
CONF_ENTRY_TYPE: Final = "entry_type"
CONF_REMINDERS: Final = "reminders"
CONF_PAYMENT_SOURCE: Final = "payment_source"
CONF_MODE: Final = "mode"
CONF_ABO: Final = "abo"

# How a recurring entry is settled
MODE_AUTO: Final = "auto"  # standing order / direct debit / card / fixed income: booked on its own
MODE_MANUAL: Final = "manual"  # fixed amount, you pay it yourself and tick it off
MODE_VARIABLE: Final = "variable"  # bill with changing amount (power, water): check, pay, tick off
MODES: Final = [MODE_AUTO, MODE_MANUAL, MODE_VARIABLE]
MODE_LABELS_DE: Final = {
    MODE_AUTO: "Automatisch (Dauerauftrag / Lastschrift / Karte)",
    MODE_MANUAL: "Manuell bezahlen (fester Betrag)",
    MODE_VARIABLE: "Variabler Betrag (Rechnung prüfen)",
}
# Real bookings averaged for the estimate of a variable bill
VARIABLE_AVERAGE_OF: Final = 3

TYPE_EXPENSE: Final = "expense"
TYPE_INCOME: Final = "income"
ENTRY_TYPES: Final = [TYPE_EXPENSE, TYPE_INCOME]

# 0 = on the due day (and daily while overdue)
DEFAULT_REMINDER_DAYS: Final = 0
# Reminder choices in the dashboard form: -1 = off, 0 = on the due day, n = n days before
REMINDER_OFF: Final = -1
REMINDER_CHOICES: Final = {
    REMINDER_OFF: "Aus",
    0: "Am Fälligkeitstag",
    1: "1 Tag vorher",
    2: "2 Tage vorher",
    3: "3 Tage vorher",
    5: "5 Tage vorher",
    7: "7 Tage vorher",
    14: "14 Tage vorher",
}

INTERVAL_WEEKS: Final = {"weekly": 1, "biweekly": 2}
INTERVAL_MONTHS: Final = {"monthly": 1, "quarterly": 3, "semiannual": 6, "yearly": 12}
INTERVALS: Final = [*INTERVAL_WEEKS, *INTERVAL_MONTHS]

# Factor to normalise one payment to a monthly amount
MONTHLY_FACTOR: Final = {
    "weekly": 52 / 12,
    "biweekly": 26 / 12,
    "monthly": 1.0,
    "quarterly": 1 / 3,
    "semiannual": 1 / 6,
    "yearly": 1 / 12,
}

EXPENSE_CATEGORIES: Final = [
    "housing",
    "utilities",
    "telecom",
    "insurance",
    "mobility",
    "health",
    "food",
    "streaming",
    "software",
    "loans",
    "taxes",
    "education",
    "savings",
    "other",
]
INCOME_CATEGORIES: Final = [
    "salary",
    "side_income",
    "rental_income",
    "pension",
    "investment",
    "other_income",
]
CATEGORIES: Final = [*EXPENSE_CATEGORIES, *INCOME_CATEGORIES]
# German labels for dashboard tables and exports (same as translations/de.json).
CATEGORY_LABELS_DE: Final = {
    "housing": "Wohnen & Miete",
    "utilities": "Strom, Wasser & Energie",
    "telecom": "Internet & Handy",
    "insurance": "Versicherung",
    "mobility": "Mobilität",
    "health": "Gesundheit & Fitness",
    "food": "Lebensmittel & Haushalt",
    "streaming": "Streaming",
    "software": "Software & Apps",
    "loans": "Kredite & Raten",
    "taxes": "Steuern & Gebühren",
    "education": "Bildung & Kinder",
    "savings": "Sparen & Vorsorge",
    "other": "Sonstige Ausgaben",
    "salary": "Lohn & Gehalt",
    "side_income": "Nebeneinkommen",
    "rental_income": "Mieteinnahmen",
    "pension": "Rente & Pension",
    "investment": "Zinsen & Dividenden",
    "other_income": "Sonstige Einnahmen",
    "transfer": "Überweisung",
    "adjustment": "Saldo-Korrektur",
}
INTERVAL_LABELS_DE: Final = {
    "weekly": "wöchentlich",
    "biweekly": "alle 2 Wochen",
    "monthly": "monatlich",
    "quarterly": "vierteljährlich",
    "semiannual": "halbjährlich",
    "yearly": "jährlich",
}
# Default of the "Abo" flag (shown as one "Abos" line per currency in the fixed-cost plan).
ABO_CATEGORIES: Final = ("streaming", "software")
# Only used for bookings, not for subscriptions
CATEGORY_TRANSFER: Final = "transfer"
CATEGORY_ADJUSTMENT: Final = "adjustment"
TRANSACTION_CATEGORIES: Final = [*CATEGORIES, CATEGORY_TRANSFER, CATEGORY_ADJUSTMENT]
NON_BUDGET_CATEGORIES: Final = {CATEGORY_TRANSFER, CATEGORY_ADJUSTMENT}

# Key of the overall monthly budget in the per-currency budget dict
BUDGET_TOTAL: Final = "_total"

DUE_SOON_DAYS: Final = 7

EVENT_PAYMENT_DUE: Final = f"{DOMAIN}_payment_due"
SIGNAL_UPDATE: Final = f"{DOMAIN}_update_{{}}"

STORAGE_VERSION: Final = 1

# Services
SERVICE_ADD_TRANSACTION: Final = "add_transaction"
SERVICE_DELETE_TRANSACTION: Final = "delete_transaction"
SERVICE_MARK_SPECIAL: Final = "mark_special"
SERVICE_ADD_TRANSFER: Final = "add_transfer"
SERVICE_SET_BALANCE: Final = "set_balance"
SERVICE_SETTLE_CARD: Final = "settle_card"
SERVICE_ADD_SUBSCRIPTION: Final = "add_subscription"
SERVICE_MARK_PAID: Final = "mark_paid"
SERVICE_GET_TRANSACTIONS: Final = "get_transactions"
SERVICE_SET_BUDGET: Final = "set_budget"
SERVICE_EXPORT: Final = "export"
SERVICE_GET_DASHBOARD: Final = "get_dashboard"

# Max. bookings listed in a state attribute (recorder friendliness)
MAX_LISTED_TRANSACTIONS: Final = 100
RATE_API_URL: Final = "https://api.frankfurter.dev/v1/latest?base=CHF&symbols=THB"
