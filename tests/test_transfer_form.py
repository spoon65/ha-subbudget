"""Transfer between own accounts from the dashboard form."""

import json

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.subbudget.const import DOMAIN, RATE_API_URL


def _entry() -> MockConfigEntry:
    acc = lambda sid, title, bank, cur, bal: ConfigSubentryData(  # noqa: E731
        subentry_id=sid, subentry_type="account", title=title, unique_id=None,
        data={"bank_id": bank, "currency": cur, "opening_balance": bal},
    )
    return MockConfigEntry(
        domain=DOMAIN,
        title="SubBudget",
        data={},
        options={"reminder_time": "09:00:00", "persistent_notification": False, "rate_entity": "sensor.chf_thb_kurs"},
        subentries_data=[
            ConfigSubentryData(subentry_id="bank_ubs", subentry_type="bank", title="UBS", unique_id=None, data={}),
            ConfigSubentryData(subentry_id="bank_wise", subentry_type="bank", title="WISE", unique_id=None, data={}),
            acc("acc_priv", "Privatkonto", "bank_ubs", "CHF", 1000.0),
            acc("acc_spar", "Sparkonto", "bank_ubs", "CHF", 0.0),
            acc("acc_thb", "THB Konto", "bank_wise", "THB", 0.0),
            ConfigSubentryData(subentry_id="card_visa", subentry_type="card", title="Visa", unique_id=None,
                               data={"account_id": "acc_priv", "own_balance": True}),
        ],
    )


def val(hass, eid):
    st = hass.states.get(eid)
    assert st is not None, (eid, sorted(s.entity_id for s in hass.states.async_all()))
    return float(st.state)


async def _call(hass, domain, service, data):
    await hass.services.async_call(domain, service, data, blocking=True)
    await hass.async_block_till_done()


async def test_transfer_form(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    freezer.move_to("2026-12-07 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    hass.states.async_set("sensor.chf_thb_kurs", "40.0", {"unit_of_measurement": "THB"})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    src = "select.subbudget_booking_account_card"
    dst = "select.subbudget_transfer_to_account"
    received = "number.subbudget_transfer_amount_received"
    button = "button.subbudget_book_transfer"

    # Same bank, same currency: Privatkonto -> Sparkonto
    await _call(hass, "select", "select_option", {"entity_id": src, "option": "UBS · Privatkonto"})
    assert hass.states.get(dst).state == "UBS · Sparkonto"  # default: first other account
    await _call(hass, "number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 300})
    await _call(hass, "button", "press", {"entity_id": button})
    assert val(hass, "sensor.ubs_privatkonto_balance") == 700.0
    assert val(hass, "sensor.ubs_sparkonto_balance") == 300.0
    assert val(hass, "sensor.chf_booked_spending_this_month") == 0.0  # transfers stay out of the budget
    saved = hass.states.get("sensor.subbudget_bookings").attributes["last_saved"]
    assert saved["text"] == "Umbuchung UBS · Privatkonto → UBS · Sparkonto: 300.00 CHF (07.12.2026)", saved
    assert val(hass, "number.subbudget_booking_amount") == 0  # form cleared

    # Other currency with the received amount typed in
    await _call(hass, "select", "select_option", {"entity_id": dst, "option": "WISE · THB Konto"})
    await _call(hass, "number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 100})
    await _call(hass, "number", "set_value", {"entity_id": received, "value": 3950})
    await _call(hass, "button", "press", {"entity_id": button})
    assert val(hass, "sensor.ubs_privatkonto_balance") == 600.0
    assert val(hass, "sensor.wise_thb_konto_balance") == 3950.0

    # Without received amount the rate is used
    await _call(hass, "number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 10})
    await _call(hass, "button", "press", {"entity_id": button})
    assert val(hass, "sensor.wise_thb_konto_balance") == 4350.0

    # Same account, or a card as source -> clear errors
    await _call(hass, "select", "select_option", {"entity_id": dst, "option": "UBS · Privatkonto"})
    await _call(hass, "number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 5})
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    await _call(hass, "select", "select_option", {"entity_id": src, "option": "💳 Visa"})
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)

    dash = await hass.services.async_call(DOMAIN, "get_dashboard", {"style": "enhanced"}, blocking=True, return_response=True)
    text = json.dumps(dash, ensure_ascii=False)
    assert text.count("↔️ Umbuchung zwischen eigenen Konten") == 2  # one per bank tab
    assert button in text and dst in text and received in text
