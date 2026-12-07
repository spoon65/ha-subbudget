"""Credit cards with their own balance and the monthly card bill."""

import json

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.subbudget.const import DOMAIN, RATE_API_URL


def _entry(own_balance: bool = True) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="SubBudget",
        data={},
        options={"reminder_time": "09:00:00", "persistent_notification": False, "rate_entity": "sensor.chf_thb_kurs"},
        subentries_data=[
            ConfigSubentryData(subentry_id="bank_ubs", subentry_type="bank", title="UBS", unique_id=None, data={}),
            ConfigSubentryData(subentry_id="acc_ubs", subentry_type="account", title="Privatkonto", unique_id=None,
                               data={"bank_id": "bank_ubs", "currency": "CHF", "opening_balance": 1000.0}),
            ConfigSubentryData(subentry_id="card_visa", subentry_type="card", title="Visa", unique_id=None,
                               data={"account_id": "acc_ubs", "credit_limit": 5000, "own_balance": own_balance}),
            ConfigSubentryData(subentry_id="card_virt", subentry_type="card", title="Virtuell Visa", unique_id=None,
                               data={"account_id": "acc_ubs", "settle_with": "card_visa"}),
        ],
    )


def val(hass, eid):
    st = hass.states.get(eid)
    assert st is not None, (eid, sorted(s.entity_id for s in hass.states.async_all()))
    return None if st.state in ("unknown", "unavailable") else float(st.state)


async def _setup(hass, aioclient_mock, freezer, **kw):
    freezer.move_to("2026-12-01 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    hass.states.async_set("sensor.chf_thb_kurs", "40.0", {"unit_of_measurement": "THB"})
    entry = _entry(**kw)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_card_with_own_balance(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    await _setup(hass, aioclient_mock, freezer)
    add = lambda **d: hass.services.async_call(DOMAIN, "add_transaction", d, blocking=True)  # noqa: E731

    await add(source="Visa", amount=100, category="food", description="Migros", date="2026-12-02")
    await add(source="Virtuell Visa", amount=20, category="software", description="Spotify", date="2026-12-03")
    await hass.async_block_till_done()

    # Purchases stay on the card: account untouched, card shows what is open (both cards on one bill)
    assert val(hass, "sensor.ubs_privatkonto_balance") == 1000.0
    assert val(hass, "sensor.visa_open_balance") == 120.0
    assert "sensor.virtuell_visa_open_balance" not in {s.entity_id for s in hass.states.async_all()}
    st = hass.states.get("sensor.visa_open_balance")
    assert st.attributes["cards"] == ["Visa", "Virtuell Visa"]
    assert len(st.attributes["transactions"]) == 2
    assert st.attributes["available"] == 4880.0
    # Budget still counts the purchases, total wealth counts the open bill
    assert val(hass, "sensor.chf_booked_spending_this_month") == 120.0
    assert val(hass, "sensor.subbudget_total_balance_all_accounts") == 880.0
    assert hass.states.get("sensor.virtuell_visa_spent_this_month").attributes["settled_with"] == "Visa"

    # Bill higher than recorded: difference is booked as an expense, account pays the bill
    freezer.move_to("2026-12-23 08:00:00+00:00")
    resp = await hass.services.async_call(
        DOMAIN, "settle_card", {"card": "Visa", "amount": 125.5}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    assert resp["recorded"] == 120.0 and resp["difference"] == 5.5 and resp["difference_booked"] == 5.5
    assert resp["open_after"] == 0.0
    assert val(hass, "sensor.ubs_privatkonto_balance") == 874.5
    assert val(hass, "sensor.visa_open_balance") == 0.0
    assert hass.states.get("sensor.visa_open_balance").attributes["last_settlement"] == "2026-12-23"
    assert val(hass, "sensor.chf_booked_spending_this_month") == 125.5  # transfer not counted twice
    assert val(hass, "sensor.subbudget_total_balance_all_accounts") == 874.5

    # Purchases after the cut-off: bill lower than recorded, the rest stays open
    await add(source="Visa", amount=30, description="Coop", date="2026-12-24")
    await add(source="Visa", amount=50, description="Shell", date="2026-12-26")
    freezer.move_to("2027-01-23 08:00:00+00:00")
    resp = await hass.services.async_call(
        DOMAIN, "settle_card", {"card": "sensor.visa_spent_this_month", "amount": 30}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    assert resp["difference"] == -50.0 and resp["stays_open"] == 50.0 and resp["difference_booked"] == 0.0
    assert val(hass, "sensor.visa_open_balance") == 50.0
    # The open list shows what is still unpaid (Shell), not what the bill covered
    texts = [t["text"] for t in hass.states.get("sensor.visa_open_balance").attributes["transactions"]]
    assert texts == ["Shell"], texts
    assert val(hass, "sensor.ubs_privatkonto_balance") == 844.5

    # Deleting the bill removes both legs of the transfer
    await hass.services.async_call(DOMAIN, "delete_transaction", {"transaction_id": resp["transaction_id"]}, blocking=True)
    txs = await hass.services.async_call(DOMAIN, "get_transactions", {"start": "2027-01-23", "end": "2027-01-23"},
                                         blocking=True, return_response=True)
    assert txs["transactions"] == []


async def test_card_bill_dashboard_form(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    await _setup(hass, aioclient_mock, freezer)
    await hass.services.async_call(DOMAIN, "add_transaction", {"source": "Visa", "amount": 80}, blocking=True)

    sel = "select.subbudget_booking_account_card"
    await hass.services.async_call("select", "select_option", {"entity_id": sel, "option": "💳 Visa"}, blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 80}, blocking=True)
    await hass.async_block_till_done()
    preview = hass.states.get("sensor.visa_open_balance").attributes["preview"]
    assert preview["recorded"] == 80.0 and preview["bill"] == 80.0 and preview["difference"] == 0.0

    await hass.services.async_call("button", "press", {"entity_id": "button.subbudget_book_card_bill"}, blocking=True)
    await hass.async_block_till_done()
    assert val(hass, "sensor.visa_open_balance") == 0.0
    assert val(hass, "sensor.ubs_privatkonto_balance") == 920.0
    saved = hass.states.get("sensor.subbudget_bookings").attributes["last_saved"]
    assert saved["text"].startswith("Kartenabrechnung Visa: Rechnung 80.00 CHF, erfasst 80.00 CHF, stimmt genau"), saved

    # Account picked instead of a card -> clear error
    await hass.services.async_call("select", "select_option", {"entity_id": sel, "option": "UBS · Privatkonto"}, blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 10}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("button", "press", {"entity_id": "button.subbudget_book_card_bill"}, blocking=True)

    dash = await hass.services.async_call(DOMAIN, "get_dashboard", {"style": "enhanced"}, blocking=True, return_response=True)
    text = json.dumps(dash, ensure_ascii=False)
    assert "Visa-Abrechnung" in text and "button.subbudget_book_card_bill" in text
    assert "sensor.visa_open_balance" in text and "inkl. Virtuell Visa" in text


async def test_card_without_own_balance_unchanged(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    await _setup(hass, aioclient_mock, freezer, own_balance=False)
    await hass.services.async_call(DOMAIN, "add_transaction", {"source": "Visa", "amount": 100}, blocking=True)
    await hass.async_block_till_done()
    assert val(hass, "sensor.ubs_privatkonto_balance") == 900.0
    assert hass.states.get("sensor.visa_open_balance") is None
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "settle_card", {"card": "Visa", "amount": 100}, blocking=True)
