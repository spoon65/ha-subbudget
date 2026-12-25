"""Execution modes: automatic, manual and variable entries."""

from types import MappingProxyType
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events, async_mock_service
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigSubentry, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.subbudget.const import DOMAIN, EVENT_PAYMENT_DUE, RATE_API_URL


def _sub(sid: str, title: str, **data) -> ConfigSubentryData:
    base = {"currency": "CHF", "interval": "monthly", "category": "other", "reminder_days": 3}
    return ConfigSubentryData(subentry_id=sid, subentry_type="subscription", title=title, unique_id=None, data={**base, **data})


def _entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="SubBudget",
        data={},
        options={"reminder_time": "09:00:00", "persistent_notification": False, "notify_action": "notify.phone"},
        subentries_data=[
            ConfigSubentryData(subentry_id="bank_ubs", subentry_type="bank", title="UBS", unique_id=None, data={}),
            ConfigSubentryData(subentry_id="acc_ubs", subentry_type="account", title="Privatkonto", unique_id=None,
                               data={"bank_id": "bank_ubs", "currency": "CHF", "opening_balance": 1000.0}),
            ConfigSubentryData(subentry_id="card_visa", subentry_type="card", title="Visa", unique_id=None,
                               data={"account_id": "acc_ubs"}),
            # standing order (new style)
            _sub("sub_ahv", "AHV", amount=500.0, start_date="2026-11-30", category="insurance", mode="auto",
                 payment_source="acc_ubs"),
            # fixed income, automatic
            _sub("sub_lohn", "Lohn", amount=6000.0, start_date="2026-11-25", category="salary", entry_type="income",
                 mode="auto", payment_source="acc_ubs"),
            # card subscription from an older version (auto_advance, no reminders key) -> auto, no reminder, Abo
            _sub("sub_spotify", "Spotify", amount=12.95, start_date="2026-12-04", category="streaming",
                 auto_advance=True, payment_source="card_visa"),
            # manual payment
            _sub("sub_miete", "Miete", amount=1500.0, start_date="2026-12-05", category="housing", mode="manual",
                 payment_source="acc_ubs"),
            # variable bill with estimate, gym marked as Abo although not streaming/software
            _sub("sub_strom", "Strom", amount=80.0, start_date="2026-12-06", category="utilities", mode="variable",
                 payment_source="acc_ubs", payee="EKZ"),
            _sub("sub_gym", "Fitness", amount=70.0, start_date="2026-12-20", category="health", mode="auto",
                 abo=True, payment_source="card_visa"),
        ],
    )


async def _setup(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory) -> MockConfigEntry:
    freezer.move_to("2026-12-03 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _todo(hass: HomeAssistant) -> list[str]:
    resp = await hass.services.async_call(
        "todo", "get_items", {"entity_id": "todo.subbudget_open_payments"}, blocking=True, return_response=True
    )
    return [i["summary"] for i in resp["todo.subbudget_open_payments"]["items"]]


async def test_modes_model_and_lists(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    entry = await _setup(hass, aioclient_mock, freezer)
    m = entry.runtime_data
    subs = m.subscriptions
    # migration + defaults
    assert subs["sub_spotify"].mode == "auto" and not subs["sub_spotify"].reminders and subs["sub_spotify"].abo
    assert subs["sub_ahv"].mode == "auto" and not subs["sub_ahv"].reminders and not subs["sub_ahv"].abo
    assert subs["sub_miete"].reminders and subs["sub_strom"].reminders
    assert subs["sub_gym"].abo

    # automatic ones move on by themselves (history before setup is not back-filled)
    assert m.next_due("sub_ahv").isoformat() == "2026-12-30"
    assert m.next_due("sub_lohn").isoformat() == "2026-12-25"
    assert m.transactions == []

    # to-do list: only things you have to do (manual + variable)
    assert await _todo(hass) == ["Miete – 1'500.00 CHF", "Strom – Schätzung ≈ 80.00 CHF"]

    # badges for "Nächste Zahlungen"
    spotify = hass.states.get("sensor.spotify_next_payment").attributes
    assert spotify["badge"] == "🔄 Auto-Abbuchung · 💳 Visa" and spotify["mode"] == "auto" and spotify["abo"]
    assert hass.states.get("sensor.lohn_next_payment").attributes["badge"].startswith("💰 Auto-Eingang")
    assert hass.states.get("sensor.miete_next_payment").attributes["badge"].startswith("✋ Manuell")
    assert hass.states.get("sensor.strom_next_payment").attributes["badge"] == "🧾 Schätzung · Privatkonto"

    # fixed costs: Abo flag instead of category, mode per item
    items = {i["name"]: i for i in hass.states.get("sensor.subbudget_fixed_costs_per_month").attributes["items"]}
    assert items["Fitness"]["abo"] and items["Spotify"]["abo"] and not items["Miete"]["abo"]
    assert items["Strom"]["mode"] == "variable" and items["Strom"]["variable"]

    # dashboard renders with the new fields
    dash = await hass.services.async_call(DOMAIN, "get_dashboard", {}, blocking=True, return_response=True)
    text = str(dash)
    assert "select.subbudget_execution" in text and "Zu erledigen" in text


async def test_reminders_per_mode(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    calls = async_mock_service(hass, "notify", "phone")
    entry = await _setup(hass, aioclient_mock, freezer)
    events = async_capture_events(hass, EVENT_PAYMENT_DUE)

    async def check(day: str) -> list[str]:
        events.clear()
        freezer.move_to(f"{day} 08:00:00+00:00")
        await hass.services.async_call("button", "press", {"entity_id": "button.subbudget_check_reminders_now"}, blocking=True)
        await hass.async_block_till_done()
        # (jumping a day ahead also runs the scheduled 09:00 check, hence the set)
        return sorted({e.data["name"] for e in events})

    # 03.12.: Strom (06.12.) is 3 days ahead; Spotify (04.12., auto) never nags
    assert await check("2026-12-03") == ["Strom"]
    assert "Rechnung prüfen" in calls[-1].data["message"] and calls[-1].data["title"] == "🧾 Rechnung prüfen"
    # 04.12.: Spotify due today -> booked automatically on the due day, no reminder
    assert await check("2026-12-04") == []
    spotify = next(t for t in entry.runtime_data.transactions if t.description == "Spotify")
    assert spotify.amount == 12.95 and spotify.card_id == "card_visa" and spotify.date.isoformat() == "2026-12-04"
    assert entry.runtime_data.next_due("sub_spotify").isoformat() == "2027-01-04"
    # 05.12.: Miete due today (manual)
    assert await check("2026-12-05") == ["Miete"]
    # 08.12.: Miete and Strom overdue -> daily
    assert await check("2026-12-08") == ["Miete", "Strom"]

    # switch reminders on for the automatic Fitness: only one heads-up, 3 days before
    m = entry.runtime_data
    sub = entry.subentries["sub_gym"]
    hass.config_entries.async_update_subentry(entry, sub, data={**sub.data, "reminders": True})
    await hass.async_block_till_done()
    assert "Fitness" in await check("2026-12-17")
    assert "automatisch abgebucht" in next(c for c in calls if "Fitness" in c.data["message"]).data["message"]
    assert "Fitness" not in await check("2026-12-20")


async def test_variable_bill(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    entry = await _setup(hass, aioclient_mock, freezer)
    m = entry.runtime_data

    async def call(domain, service, data, **kw):
        r = await hass.services.async_call(domain, service, data, blocking=True, **kw)
        await hass.async_block_till_done()
        return r

    # The bill arrives: book the real amount by hand (text mentions the name or the payee)
    await call(DOMAIN, "add_transaction", {"source": "acc_ubs", "amount": 95.5, "category": "utilities",
                                           "description": "EKZ Rechnung November"}, return_response=True)
    tx = next(t for t in m.transactions if t.description == "EKZ Rechnung November")
    assert tx.subscription_id == "sub_strom"
    # the running month still plans with the estimate until it is ticked off
    assert m.subscriptions["sub_strom"].amount == 80.0 and m.subscriptions["sub_strom"].estimate == 80.0
    assert hass.states.get("sensor.strom_next_payment").attributes["badge"] == "🧾 Schätzung · Privatkonto"

    # tick it off: marked done, no second booking
    count = len(m.transactions)
    items = await _todo(hass)
    strom = next(i for i in items if i.startswith("Strom"))
    await call("todo", "update_item", {"entity_id": "todo.subbudget_open_payments", "item": strom, "status": "completed"})
    assert len(m.transactions) == count
    assert m.next_due("sub_strom").isoformat() == "2027-01-06"
    assert not any(i.startswith("Strom") for i in await _todo(hass))
    # ticked off, but December is still running: still the estimate
    assert m.subscriptions["sub_strom"].amount == 80.0

    # next month: tick first, book afterwards -> still linked; average of real payments
    freezer.move_to("2027-01-07 08:00:00+00:00")
    await call(DOMAIN, "mark_paid", {"subscription": "Strom"})
    # variable without a matching booking: the current estimate (Ø) is booked so the account goes down
    strom = [t for t in m.transactions if t.subscription_id == "sub_strom"]
    assert len(strom) == 2
    est = strom[-1]
    assert est.estimated and est.amount == 95.5
    await call(DOMAIN, "add_transaction", {"source": "acc_ubs", "amount": 104.5, "category": "utilities",
                                           "description": "Strom Dezember"}, return_response=True)
    # the real bill replaces the estimate (no double booking)
    strom = [t for t in m.transactions if t.subscription_id == "sub_strom"]
    assert len(strom) == 2 and not any(t.estimated for t in strom)
    # December is complete now: its real payment replaces the estimate
    assert m.subscriptions["sub_strom"].amount == 95.5
    assert hass.states.get("sensor.strom_next_payment").attributes["badge"] == "🧾 Ø echte Zahlungen · Privatkonto"

    # mark_paid with the actual amount books exactly that
    await call(DOMAIN, "mark_paid", {"subscription": "Strom", "amount": 90.0})
    last = m.transactions[-1]
    assert last.amount == 90.0 and last.subscription_id == "sub_strom"
    # monthly average uses the real amounts, not the old estimate
    fixed = {i["name"]: i for i in hass.states.get("sensor.subbudget_fixed_costs_per_month").attributes["items"]}
    assert fixed["Strom"]["amount"] == 95.5

    # February: payments are summed per month (December 95.5, January 104.5 + 90), then averaged
    freezer.move_to("2027-02-02 08:00:00+00:00")
    m._refresh_variable()
    assert m.subscriptions["sub_strom"].amount == 145.0

    # deleting a real payment recalculates the average
    await call(DOMAIN, "delete_transaction", {"transaction_id": last.id}, return_response=True)
    assert m.subscriptions["sub_strom"].amount == 100.0


async def test_manual_and_dashboard_form(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    entry = await _setup(hass, aioclient_mock, freezer)
    m = entry.runtime_data

    async def call(domain, service, data):
        await hass.services.async_call(domain, service, data, blocking=True)
        await hass.async_block_till_done()

    # manual: ticking off books the fixed amount
    await call("todo", "update_item", {"entity_id": "todo.subbudget_open_payments", "item": "Miete – 1'500.00 CHF", "status": "completed"})
    assert any(t.description == "Miete" and t.amount == 1500.0 for t in m.transactions)

    # new variable bill from the dashboard form
    await call("text", "set_value", {"entity_id": "text.subbudget_booking_description_name", "value": "Wasser"})
    await call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 40})
    await call("select", "select_option", {"entity_id": "select.subbudget_subscription_interval", "option": "vierteljährlich"})
    # reminder field follows the mode: automatic = 0, variable = 3
    await call("select", "select_option", {"entity_id": "select.subbudget_execution", "option": "Automatisch (Dauerauftrag / Lastschrift / Karte)"})
    assert hass.states.get("select.subbudget_reminder").state == "Aus"
    await call("select", "select_option", {"entity_id": "select.subbudget_execution", "option": "Variabler Betrag (Rechnung prüfen)"})
    assert hass.states.get("select.subbudget_reminder").state == "Am Fälligkeitstag"
    await call("button", "press", {"entity_id": "button.subbudget_save_as_subscription"})
    wasser = next(v for v in entry.subentries.values() if v.title == "Wasser")
    assert wasser.data["mode"] == "variable" and wasser.data["reminders"] and not wasser.data["auto_advance"]

    # edit Spotify: switch to "Ja, Abo" stays, reminders 0 -> off
    m = entry.runtime_data
    sel = "select.subbudget_edit_entry"
    opt = next(o for o in hass.states.get(sel).attributes["options"] if "Spotify" in o)
    await call("select", "select_option", {"entity_id": sel, "option": opt})
    assert hass.states.get("select.subbudget_execution").state.startswith("Automatisch")
    assert hass.states.get("select.subbudget_is_a_subscription") is None
    await call("select", "select_option", {"entity_id": sel, "option": opt})
    await call("select", "select_option", {"entity_id": "select.subbudget_execution", "option": "Manuell bezahlen (fester Betrag)"})
    await call("button", "press", {"entity_id": "button.subbudget_save_change"})
    spotify = entry.runtime_data.subscriptions["sub_spotify"]
    assert spotify.mode == "manual" and spotify.reminders and spotify.abo

    # automatic -> variable (stored reminders off): the new mode's default (on, 3 days) applies
    opt = next(o for o in hass.states.get(sel).attributes["options"] if "Fitness" in o)
    hass.config_entries.async_update_subentry(entry, entry.subentries["sub_gym"],
                                              data={**entry.subentries["sub_gym"].data, "reminders": False})
    await hass.async_block_till_done()
    await call("select", "select_option", {"entity_id": sel, "option": opt})
    await call("select", "select_option", {"entity_id": "select.subbudget_execution", "option": "Variabler Betrag (Rechnung prüfen)"})
    assert hass.states.get("select.subbudget_reminder").state == "Am Fälligkeitstag"
    await call("button", "press", {"entity_id": "button.subbudget_save_change"})
    gym = entry.runtime_data.subscriptions["sub_gym"]
    assert gym.mode == "variable" and gym.reminders and gym.reminder_days == 0


async def test_recent_descriptions(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    """Earlier booking texts can be picked again, so the same payee keeps the same text."""
    entry = await _setup(hass, aioclient_mock, freezer)
    m = entry.runtime_data

    async def call(domain, service, data, **kw):
        await hass.services.async_call(domain, service, data, blocking=True, **kw)
        await hass.async_block_till_done()

    await call(DOMAIN, "add_transaction", {"source": "card_visa", "amount": 33.0, "category": "utilities",
                                           "description": "Wasser PWA"}, return_response=True)
    sel = "select.subbudget_recent_descriptions"
    opts = hass.states.get(sel).attributes["options"]
    assert opts[0] == "– Vorlage wählen –" and opts[1] == "Wasser PWA"
    assert "Strom" in opts  # names of the fixed costs are offered too

    await call("select", "select_option", {"entity_id": sel, "option": "Wasser PWA"})
    assert hass.states.get("text.subbudget_booking_description_name").state == "Wasser PWA"
    assert hass.states.get("select.subbudget_booking_category").state == "Strom, Wasser & Energie"
    assert hass.states.get("select.subbudget_booking_account_card").state == "💳 Visa"
    assert hass.states.get(sel).state == "Wasser PWA"
    await call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 35})
    await call("button", "press", {"entity_id": "button.subbudget_save_booking"})
    assert [t.description for t in m.transactions] == ["Wasser PWA", "Wasser PWA"]
    assert hass.states.get(sel).state == "– Vorlage wählen –"  # form cleared


async def test_reminder_on_due_day(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    """'Am Fälligkeitstag': nothing before, then on the day and daily until ticked off."""
    calls = async_mock_service(hass, "notify", "phone")
    entry = await _setup(hass, aioclient_mock, freezer)
    events = async_capture_events(hass, EVENT_PAYMENT_DUE)
    for sid in ("sub_miete", "sub_strom"):
        sub = entry.subentries[sid]
        hass.config_entries.async_update_subentry(entry, sub, data={**sub.data, "reminder_days": 0})
        await hass.async_block_till_done()
    assert entry.runtime_data.subscriptions["sub_strom"].reminder_days == 0

    async def check(day: str) -> list[str]:
        events.clear()
        freezer.move_to(f"{day} 08:00:00+00:00")
        await hass.services.async_call("button", "press", {"entity_id": "button.subbudget_check_reminders_now"}, blocking=True)
        await hass.async_block_till_done()
        return sorted({e.data["name"] for e in events})

    print({k: (v.reminder_days, v.reminders) for k, v in entry.runtime_data.subscriptions.items()}, entry.subentries["sub_strom"].data)
    assert await check("2026-12-03") == []
    assert await check("2026-12-05") == ["Miete"]
    assert await check("2026-12-06") == ["Miete", "Strom"]
    assert "heute" in next(c for c in calls if "Strom" in c.data["message"]).data["message"]

    # automatic with "Am Fälligkeitstag": one note on the day it was debited
    sub = entry.subentries["sub_gym"]
    hass.config_entries.async_update_subentry(entry, sub, data={**sub.data, "reminders": True, "reminder_days": 0})
    await hass.async_block_till_done()
    assert "Fitness" not in await check("2026-12-19")
    assert "Fitness" in await check("2026-12-20")
    assert "heute automatisch abgebucht" in next(c for c in calls if "Fitness" in c.data["message"]).data["message"]
    assert "Fitness" not in await check("2026-12-21")


async def test_confirm_payment_form(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    """Pick an open variable bill, correct the pre-filled amount, book it."""
    entry = await _setup(hass, aioclient_mock, freezer)
    m = entry.runtime_data

    async def call(domain, service, data, **kw):
        r = await hass.services.async_call(domain, service, data, blocking=True, **kw)
        await hass.async_block_till_done()
        return r

    pay = "select.subbudget_confirm_payment"
    label = next(o for o in hass.states.get(pay).attributes["options"] if o.startswith("Strom"))
    await call("select", "select_option", {"entity_id": pay, "option": label})
    assert float(hass.states.get("number.subbudget_booking_amount").state) == 80.0
    await call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 87.35})
    await call("button", "press", {"entity_id": "button.subbudget_book_payment"})
    tx = m.transactions[-1]
    assert tx.amount == 87.35 and tx.subscription_id == "sub_strom" and not tx.estimated
    assert m.next_due("sub_strom").isoformat() == "2027-01-06"
    assert not any(o.startswith("Strom") for o in hass.states.get(pay).attributes["options"])
    assert hass.states.get(pay).state == "– nichts gewählt –"


async def test_confirm_payment_other_account(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory
):
    """The stored account is pre-selected; another one counts for this payment only."""
    entry = _entry()
    freezer.move_to("2026-12-03 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry.add_to_hass(hass)
    for sid, title, cur in (("acc_spar", "Sparkonto", "CHF"), ("acc_thb", "Daily", "THB")):
        hass.config_entries.async_add_subentry(entry, ConfigSubentry(
            subentry_id=sid, subentry_type="account", title=title, unique_id=None,
            data=MappingProxyType({"bank_id": "bank_ubs", "currency": cur, "opening_balance": 5000.0}),
        ))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    m = entry.runtime_data

    async def call(domain, service, data):
        await hass.services.async_call(domain, service, data, blocking=True)
        await hass.async_block_till_done()

    pay, acc = "select.subbudget_confirm_payment", "select.subbudget_payment_account"

    async def pick(name: str) -> None:
        label = next(o for o in hass.states.get(pay).attributes["options"] if o.startswith(name))
        await call("select", "select_option", {"entity_id": pay, "option": label})

    # nothing chosen yet; the stored account is pre-selected with the payment
    assert hass.states.get(acc).state == "–"
    await pick("Miete")
    assert hass.states.get(acc).state == "UBS · Privatkonto"
    await call("select", "select_option", {"entity_id": acc, "option": "UBS · Sparkonto"})
    # another payment starts with its own account again
    await pick("Strom")
    assert hass.states.get(acc).state == "UBS · Privatkonto"
    await pick("Miete")
    await call("select", "select_option", {"entity_id": acc, "option": "UBS · Sparkonto"})
    await call("button", "press", {"entity_id": "button.subbudget_book_payment"})
    assert m.balance("acc_spar") == 3500.0 and m.balance("acc_ubs") == 1000.0
    assert m.subscriptions["sub_miete"].payment_source == "acc_ubs"
    assert m.next_due("sub_miete").isoformat() == "2027-01-05"
    assert hass.states.get(acc).state == "–"

    # account in another currency: converted, the bill amount still counts for average and month
    await pick("Strom")
    await call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 90})
    await call("select", "select_option", {"entity_id": acc, "option": "UBS · Daily"})
    before = m.month_overview("CHF")["fixed_paid"]
    await call("button", "press", {"entity_id": "button.subbudget_book_payment"})
    tx = m.transactions[-1]
    assert (tx.amount, tx.currency, tx.original_amount, tx.original_currency) == (3600.0, "THB", 90.0, "CHF")
    assert m.balance("acc_thb") == 1400.0
    assert m.month_overview("CHF")["fixed_paid"] == before + 90
    freezer.move_to("2027-01-03 08:00:00+00:00")
    m._refresh_variable()
    assert m.subscriptions["sub_strom"].amount == 90.0

    # same through the action, by card name; without source the stored account is used
    await call(DOMAIN, "mark_paid", {"subscription": "Miete", "source": "Visa"})
    await call(DOMAIN, "mark_paid", {"subscription": "Miete"})
    rent = [t for t in m.transactions if t.subscription_id == "sub_miete"]
    assert [(t.account_id, t.card_id) for t in rent] == [
        ("acc_spar", None), ("acc_ubs", "card_visa"), ("acc_ubs", None)
    ]

    # no exchange rate: refused, and nothing is ticked off
    due, count = m.next_due("sub_miete"), len(m.transactions)
    with patch.object(type(m), "rate", None), pytest.raises(ServiceValidationError):
        await call(DOMAIN, "mark_paid", {"subscription": "Miete", "source": "Daily"})
    assert m.next_due("sub_miete") == due and len(m.transactions) == count
