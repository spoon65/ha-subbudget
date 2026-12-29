"""One-off expenses stay out of the monthly budget; hand-booked fixed costs count once."""

from __future__ import annotations

import json

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.subbudget.const import DOMAIN, RATE_API_URL

USED = "sensor.thb_budget_used"
SWITCH = "switch.subbudget_one_off_expense_not_in_budget"


def _sub(sid, title, amount, mode, start, category="other"):
    return ConfigSubentryData(
        subentry_id=sid, subentry_type="subscription", title=title, unique_id=None,
        data={"amount": amount, "currency": "THB", "interval": "monthly", "start_date": start,
              "category": category, "mode": mode, "payment_source": "acc", "entry_type": "expense"},
    )


async def _setup(hass, aioclient_mock, freezer) -> MockConfigEntry:
    freezer.move_to("2026-12-20 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry = MockConfigEntry(
        domain=DOMAIN, title="SubBudget", data={},
        options={"reminder_time": "09:00:00", "persistent_notification": False},
        subentries_data=[
            ConfigSubentryData(subentry_id="bank", subentry_type="bank", title="Kasikorn", unique_id=None, data={}),
            ConfigSubentryData(subentry_id="acc", subentry_type="account", title="Sparkonto", unique_id=None,
                               data={"bank_id": "bank", "currency": "THB", "opening_balance": 1_000_000.0}),
            _sub("fern", "Fern Account", 70000.0, "manual", "2026-12-25", "food"),
            _sub("auto", "Auto", 1000.0, "variable", "2026-12-28", "mobility"),
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, DOMAIN, "set_budget", {"currency": "THB", "amount": 100000})
    return entry


async def _call(hass, domain, service, data, response=False):
    result = await hass.services.async_call(domain, service, data, blocking=True, return_response=response)
    await hass.async_block_till_done()
    return result


async def _book(hass, amount, text, **extra):
    r = await _call(hass, DOMAIN, "add_transaction",
                    {"source": "Sparkonto", "amount": amount, "description": text, **extra}, True)
    return r["transaction"]


def _month(hass):
    return hass.states.get(USED).attributes["month_overview"]


def _balance(hass):
    return float(hass.states.get("sensor.kasikorn_sparkonto_balance").state)


async def test_special_expense(hass: HomeAssistant, hass_storage, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    entry = await _setup(hass, aioclient_mock, freezer)
    await _book(hass, 5000, "Makro", category="food")
    before = hass.states.get(USED)
    assert float(before.state) == 76.0  # 70000 + 1000 fixed + 5000
    ov = _month(hass)
    assert (ov["everyday_budget"], ov["everyday_percent"], ov["special"]) == (29000.0, 17.2, 0)

    # Booked with the dashboard switch: balance drops, budget does not move.
    # "Auto gekauft" also must not be taken for the variable fixed cost "Auto".
    await _call(hass, "switch", "turn_on", {"entity_id": SWITCH})
    await _call(hass, "number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 400000})
    await _call(hass, "text", "set_value", {"entity_id": "text.subbudget_booking_description_name", "value": "Auto gekauft"})
    await _call(hass, "button", "press", {"entity_id": "button.subbudget_save_booking"})
    assert hass.states.get(SWITCH).state == "off"  # form cleared
    assert _balance(hass) == 595000.0
    after = hass.states.get(USED)
    assert after.state == before.state
    assert after.attributes["spent"] == 5000.0
    assert after.attributes["special"] == 400000.0
    ov = _month(hass)
    assert ov["special"] == 400000.0
    assert ov["special_items"] == [{"date": "2026-12-20", "text": "Auto gekauft", "amount": 400000.0}]
    assert ov["fixed_planned"] == 71000.0
    assert float(hass.states.get("sensor.gesamt_budget_used").state) == 76.0

    # Survives a restart
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _month(hass)["special"] == 400000.0

    dash = json.dumps(await _call(hass, DOMAIN, "get_dashboard", {}, True), ensure_ascii=False)
    assert dash.count(SWITCH) == 2  # new booking + edit booking


async def test_mark_existing(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    entry = await _setup(hass, aioclient_mock, freezer)
    tx = await _book(hass, 200000, "Auto Anzahlung")
    assert tx["subscription_id"] == "auto"  # guessed as the variable bill
    assert float(hass.states.get(USED).state) == 270.0

    # Retroactively in the edit form
    m = entry.runtime_data
    label = next(lbl for lbl, v in m.edit_choices("tx").items() if v == f"tx:{tx['id']}")
    await _call(hass, "select", "select_option", {"entity_id": "select.subbudget_edit_booking", "option": label})
    assert hass.states.get(SWITCH).state == "off"
    await _call(hass, "switch", "turn_on", {"entity_id": SWITCH})
    await _call(hass, "button", "press", {"entity_id": "button.subbudget_save_change"})
    assert float(hass.states.get(USED).state) == 71.0
    assert _month(hass)["special"] == 200000.0
    assert _balance(hass) == 800000.0

    # Service: put it back, and again out
    await _call(hass, DOMAIN, "mark_special", {"transaction_id": tx["id"], "special": False})
    assert float(hass.states.get(USED).state) == 270.0
    await _call(hass, DOMAIN, "mark_special", {"transaction_id": tx["id"]})
    assert float(hass.states.get(USED).state) == 71.0

    # A fixed-cost payment or an income cannot be a one-off expense
    await _call(hass, DOMAIN, "mark_paid", {"subscription": "Fern Account"})
    fixed = next(t for t in m.transactions if t.subscription_id == "fern")
    income = await _book(hass, 10, "Zins", entry_type="income")
    for tid in (fixed.id, income["id"], "nope"):
        with pytest.raises(ServiceValidationError):
            await _call(hass, DOMAIN, "mark_special", {"transaction_id": tid})


async def test_hand_booked_fixed_cost_counts_once(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    await _setup(hass, aioclient_mock, freezer)
    await _book(hass, 70000, "Fern Account", category="food")
    assert _month(hass)["variable"] == 0
    await _call(hass, DOMAIN, "mark_paid", {"subscription": "Fern Account", "book": False})
    ov = _month(hass)
    assert (ov["fixed_paid"], ov["fixed_planned"], ov["variable"]) == (70000.0, 71000.0, 0)
    assert float(hass.states.get(USED).state) == 71.0
    # extra money to the same person, and a second identical payment, are everyday spending
    await _book(hass, 4815, "Fern", category="food")
    await _book(hass, 70000, "Fern Account", category="food")
    assert _month(hass)["variable"] == 74815.0


async def test_deleted_entry_keeps_its_bookings_in_budget(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    entry = await _setup(hass, aioclient_mock, freezer)
    await _call(hass, DOMAIN, "mark_paid", {"subscription": "Fern Account"})
    assert (_month(hass)["fixed_planned"], _month(hass)["variable"]) == (71000.0, 0)
    hass.config_entries.async_remove_subentry(entry, "fern")
    await hass.async_block_till_done()
    ov = _month(hass)
    assert (ov["fixed_planned"], ov["variable"], ov["used_percent"]) == (1000.0, 70000.0, 71.0)
