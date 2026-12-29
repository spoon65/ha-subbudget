"""Banks, accounts, cards, bookings and services."""

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from freezegun.api import FrozenDateTimeFactory

from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
import json

import pytest

from custom_components.subbudget.const import DOMAIN, RATE_API_URL


def _entry(**options) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="SubBudget",
        data={},
        options={"reminder_time": "09:00:00", "persistent_notification": False, "rate_entity": "sensor.chf_thb_kurs",
                 **options},
        subentries_data=[
            ConfigSubentryData(subentry_id="bank_ubs", subentry_type="bank", title="UBS", unique_id=None, data={}),
            ConfigSubentryData(subentry_id="bank_kb", subentry_type="bank", title="Kbank", unique_id=None, data={}),
            ConfigSubentryData(subentry_id="acc_ubs", subentry_type="account", title="Privatkonto", unique_id=None,
                               data={"bank_id": "bank_ubs", "currency": "CHF", "opening_balance": 1000.0}),
            ConfigSubentryData(subentry_id="acc_kb", subentry_type="account", title="Privatkonto", unique_id=None,
                               data={"bank_id": "bank_kb", "currency": "THB", "opening_balance": 20000.0}),
            ConfigSubentryData(subentry_id="card_visa", subentry_type="card", title="Visa", unique_id=None,
                               data={"account_id": "acc_ubs", "credit_limit": 5000}),
            ConfigSubentryData(subentry_id="sub_netflix", subentry_type="subscription", title="Netflix", unique_id=None,
                               data={"amount": 20.0, "currency": "CHF", "interval": "monthly", "start_date": "2026-12-05",
                                     "category": "streaming", "reminder_days": 3, "auto_advance": True,
                                     "payment_source": "card_visa"}),
            ConfigSubentryData(subentry_id="sub_condo", subentry_type="subscription", title="Condo", unique_id=None,
                               data={"amount": 12000.0, "currency": "THB", "interval": "yearly", "start_date": "2026-12-01",
                                     "category": "housing", "reminder_days": 7, "auto_advance": False,
                                     "payment_source": "acc_kb"}),
        ],
    )


def val(hass, eid):
    st = hass.states.get(eid)
    assert st is not None, (eid, sorted(s.entity_id for s in hass.states.async_all()))
    return None if st.state in ("unknown", "unavailable") else float(st.state)


async def test_accounts_bookings(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    freezer.move_to("2026-12-03 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 30.0}})
    hass.states.async_set("sensor.chf_thb_kurs", "40.0", {"unit_of_measurement": "THB"})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Wise sensor wins over ECB
    rate = hass.states.get("sensor.subbudget_exchange_rate_chf_thb")
    assert float(rate.state) == 40.0
    assert rate.attributes["source"] == "sensor.chf_thb_kurs"

    assert val(hass, "sensor.ubs_privatkonto_balance") == 1000.0
    assert val(hass, "sensor.kbank_privatkonto_balance") == 20000.0
    # 1000 CHF + 20000 THB / 40 = 1500 CHF
    assert val(hass, "sensor.subbudget_total_balance_all_accounts") == 1500.0

    # card booking in THB on a CHF card -> converted, charged to UBS account
    resp = await hass.services.async_call(
        DOMAIN, "add_transaction",
        {"source": "Visa", "amount": 400, "currency": "THB", "category": "food", "description": "7-Eleven"},
        blocking=True, return_response=True,
    )
    assert resp["transaction"]["amount"] == 10.0
    assert resp["transaction"]["original"] == "400.00 THB"
    await hass.async_block_till_done()
    assert val(hass, "sensor.visa_spent_this_month") == 10.0
    assert hass.states.get("sensor.visa_spent_this_month").attributes["available"] == 4990.0
    assert val(hass, "sensor.ubs_privatkonto_balance") == 990.0

    # ambiguous account name
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "add_transaction", {"source": "Privatkonto", "amount": 1}, blocking=True)

    # transfer CHF -> THB with rate
    resp = await hass.services.async_call(
        DOMAIN, "add_transfer",
        {"from_account": "UBS / Privatkonto", "to_account": "Kbank / Privatkonto", "amount": 100},
        blocking=True, return_response=True,
    )
    await hass.async_block_till_done()
    assert val(hass, "sensor.ubs_privatkonto_balance") == 890.0
    assert val(hass, "sensor.kbank_privatkonto_balance") == 24000.0
    # transfers don't count as income/expense
    assert hass.states.get("sensor.ubs_privatkonto_balance").attributes["expenses_this_month"] == 10.0

    # delete the transfer -> both legs gone
    out = await hass.services.async_call(
        DOMAIN, "delete_transaction", {"transaction_id": resp["sent"]["id"]}, blocking=True, return_response=True
    )
    assert out == {"removed": 2}
    await hass.async_block_till_done()
    assert val(hass, "sensor.kbank_privatkonto_balance") == 20000.0

    # balance correction
    await hass.services.async_call(DOMAIN, "set_balance", {"account": "acc_kb", "balance": 19500}, blocking=True)
    await hass.async_block_till_done()
    assert val(hass, "sensor.kbank_privatkonto_balance") == 19500.0

    # mark condo paid -> booking on Kbank account
    await hass.services.async_call(DOMAIN, "mark_paid", {"subscription": "Condo"}, blocking=True)
    await hass.async_block_till_done()
    assert val(hass, "sensor.kbank_privatkonto_balance") == 7500.0
    assert hass.states.get("sensor.condo_next_payment").state == "2027-12-01"

    # Wise rate changes -> totals follow
    hass.states.async_set("sensor.chf_thb_kurs", "50.0")
    await hass.async_block_till_done()
    assert val(hass, "sensor.subbudget_total_balance_all_accounts") == 990.0 + 150.0

    # Netflix auto-debited on the card the day after it is due
    freezer.move_to("2026-12-06 00:00:10+00:00")
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.netflix_next_payment").state == "2027-01-05"
    assert val(hass, "sensor.visa_spent_this_month") == 30.0
    assert val(hass, "sensor.ubs_privatkonto_balance") == 970.0

    month = hass.states.get("sensor.subbudget_bookings")
    assert month.state == "4"
    assert month.attributes["transactions"][0]["description"] == "Netflix"

    resp = await hass.services.async_call(
        DOMAIN, "get_transactions", {"bank": "Kbank"}, blocking=True, return_response=True
    )
    assert [t["category"] for t in resp["transactions"]] == ["housing", "adjustment"]

    # bank total: a THB-only bank is shown in THB
    kbank = hass.states.get("sensor.kbank_total_balance")
    assert kbank.attributes["thb"] == 7500.0
    assert kbank.attributes["unit_of_measurement"] == "THB"
    assert float(kbank.state) == kbank.attributes["total_thb"] == 7500.0

    # survives a restart
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert val(hass, "sensor.ubs_privatkonto_balance") == 970.0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_add_subscription_service(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    resp = await hass.services.async_call(
        DOMAIN, "add_subscription",
        {"name": "Spotify", "amount": 129, "source": "Kbank / Privatkonto", "currency": "CHF",
         "start_date": "2026-12-20", "category": "streaming"},
        blocking=True, return_response=True,
    )
    await hass.async_block_till_done()
    sub = entry.subentries[resp["subscription_id"]]
    assert sub.data["currency"] == "THB"  # account currency wins
    assert sub.data["payment_source"] == "acc_kb"
    st = hass.states.get("sensor.spotify_amount")
    assert st is not None and st.attributes["unit_of_measurement"] == "THB"


async def test_subentry_flows(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry = MockConfigEntry(domain=DOMAIN, title="SubBudget", data={}, options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    sub = hass.config_entries.subentries

    r = await sub.async_init((entry.entry_id, "account"), context={"source": "user"})
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "no_banks"
    r = await sub.async_init((entry.entry_id, "card"), context={"source": "user"})
    assert r["reason"] == "no_accounts"

    r = await sub.async_init((entry.entry_id, "bank"), context={"source": "user"})
    r = await sub.async_configure(r["flow_id"], {"name": " PostFinance "})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    bank_id = next(k for k, v in entry.subentries.items() if v.subentry_type == "bank")

    r = await sub.async_init((entry.entry_id, "account"), context={"source": "user"})
    r = await sub.async_configure(r["flow_id"], {"bank_id": bank_id, "name": "Sparkonto", "currency": "CHF", "opening_balance": 250})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert val(hass, "sensor.postfinance_sparkonto_balance") == 250.0
    acc_id = next(k for k, v in entry.subentries.items() if v.subentry_type == "account")

    r = await sub.async_init((entry.entry_id, "card"), context={"source": "user"})
    r = await sub.async_configure(r["flow_id"], {"name": "Mastercard", "account_id": acc_id})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("sensor.mastercard_spent_this_month").attributes["unit_of_measurement"] == "CHF"

    r = await sub.async_init((entry.entry_id, "subscription"), context={"source": "user"})
    r = await sub.async_configure(
        r["flow_id"],
        {"name": "Swisscom", "amount": 60.0, "currency": "THB", "payment_source": acc_id, "interval": "monthly",
         "start_date": "2026-12-05", "category": "telecom", "reminder_days": 3, "mode": "auto"},
    )
    assert r["type"] is FlowResultType.CREATE_ENTRY
    swc = next(v for v in entry.subentries.values() if v.title == "Swisscom")
    assert swc.data["currency"] == "CHF"


async def test_budgets(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    freezer.move_to("2026-12-03 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 30.0}})
    hass.states.async_set("sensor.chf_thb_kurs", "40.0")
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(DOMAIN, "set_budget", {"currency": "CHF", "amount": 1000}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_budget", {"currency": "CHF", "amount": 100, "category": "food"}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_budget", {"currency": "THB", "amount": 20000}, blocking=True)
    await hass.services.async_call(DOMAIN, "add_transaction", {"source": "Visa", "amount": 40, "category": "food"}, blocking=True)
    await hass.services.async_call(DOMAIN, "add_transaction", {"source": "acc_kb", "amount": 4000, "category": "food"}, blocking=True)
    # transfers don't eat the budget
    await hass.services.async_call(DOMAIN, "add_transfer", {"from_account": "acc_ubs", "to_account": "acc_kb", "amount": 100}, blocking=True)
    await hass.async_block_till_done()

    assert val(hass, "number.chf_monthly_budget") == 1000.0
    assert val(hass, "sensor.chf_budget_remaining") == 960.0
    # planned use like "Monat im Griff": booked 40 + Netflix 20 still due
    assert val(hass, "sensor.chf_budget_used") == 6.0
    assert hass.states.get("sensor.chf_budget_used").attributes["booked_percent"] == 4.0
    used = hass.states.get("sensor.chf_budget_used").attributes
    assert used["categories"]["food"] == {"budget": 100.0, "spent": 40.0, "forecast": 40.0, "remaining": 60.0, "percent": 40.0}
    # Netflix (20 CHF on 5.12.) still due -> forecast
    assert used["forecast"] == 60.0
    assert val(hass, "sensor.thb_booked_spending_this_month") == 4000.0
    # total in CHF: budget 1000 + 500, spent 40 + 100
    assert val(hass, "sensor.gesamt_budget_remaining") == 1360.0
    tot = hass.states.get("sensor.gesamt_budget_used")
    # gauge: CHF 40 + 20 planned, THB 4000 + Condo 12000 (=400 CHF) against 1500
    assert float(tot.state) == round(460 / 1500 * 100, 1)

    # 0 removes a category budget; dashboard number still works
    await hass.services.async_call(DOMAIN, "set_budget", {"currency": "CHF", "amount": 0, "category": "food"}, blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": "number.thb_monthly_budget", "value": 30000}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.chf_budget_used").attributes["categories"] == {}
    assert val(hass, "sensor.thb_budget_remaining") == 26000.0


async def test_dashboard_form(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    freezer.move_to("2026-12-03 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    states = sorted(s.entity_id for s in hass.states.async_all() if s.domain in ("select", "text", "date", "button", "number"))
    print(states)
    sel = "select.subbudget_booking_account_card"
    assert hass.states.get(sel).state == "UBS · Privatkonto"
    await hass.services.async_call("select", "select_option", {"entity_id": sel, "option": "💳 Visa"}, blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 12.5}, blocking=True)
    await hass.services.async_call("select", "select_option", {"entity_id": "select.subbudget_booking_category", "option": "Lebensmittel & Haushalt"}, blocking=True)
    await hass.services.async_call("text", "set_value", {"entity_id": "text.subbudget_booking_description_name", "value": "Migros"}, blocking=True)
    await hass.services.async_call("button", "press", {"entity_id": "button.subbudget_save_booking"}, blocking=True)
    await hass.async_block_till_done()
    assert val(hass, "sensor.visa_spent_this_month") == 12.5
    assert val(hass, "number.subbudget_booking_amount") == 0  # reset

    # empty form -> error
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("button", "press", {"entity_id": "button.subbudget_save_booking"}, blocking=True)

    # save as subscription
    await hass.services.async_call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 30}, blocking=True)
    await hass.services.async_call("text", "set_value", {"entity_id": "text.subbudget_booking_description_name", "value": "Gym"}, blocking=True)
    await hass.services.async_call("select", "select_option", {"entity_id": "select.subbudget_subscription_interval", "option": "monatlich"}, blocking=True)
    await hass.services.async_call("button", "press", {"entity_id": "button.subbudget_save_as_subscription"}, blocking=True)
    await hass.async_block_till_done()
    assert any(s.title == "Gym" and s.data["payment_source"] == "card_visa" for s in entry.subentries.values())
    # feedback after saving, survives the reload
    saved = hass.states.get("sensor.subbudget_bookings").attributes["last_saved"]
    assert saved["text"].startswith("Abo: Gym, 30.00 CHF monatlich, erste Fälligkeit 03.12.2026"), saved
    assert saved["time"] == "03.12.2026 08:00"
    # same (or nearly same name with same amount) again -> refused
    for name in ("gym", "Gyms"):
        await hass.services.async_call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 30}, blocking=True)
        await hass.services.async_call("text", "set_value", {"entity_id": "text.subbudget_booking_description_name", "value": name}, blocking=True)
        with pytest.raises(ServiceValidationError, match="gibt es schon"):
            await hass.services.async_call("button", "press", {"entity_id": "button.subbudget_save_as_subscription"}, blocking=True)
    await hass.services.async_call("text", "set_value", {"entity_id": "text.subbudget_booking_description_name", "value": ""}, blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 0}, blocking=True)

    # budget form
    await hass.services.async_call("select", "select_option", {"entity_id": "select.subbudget_budget_category", "option": "Lebensmittel & Haushalt"}, blocking=True)
    await hass.services.async_call("number", "set_value", {"entity_id": "number.subbudget_budget_amount", "value": 200}, blocking=True)
    await hass.services.async_call("button", "press", {"entity_id": "button.subbudget_save_budget"}, blocking=True)
    await hass.async_block_till_done()
    # Migros 12.50 + Gym 30 (automatic, first due today -> booked on its due day)
    assert hass.states.get("sensor.chf_budget_used").attributes["categories"]["food"]["spent"] == 42.5
    assert hass.states.get("sensor.subbudget_bookings").attributes["last_saved"]["text"] == (
        "Budget Lebensmittel & Haushalt: 200 CHF pro Monat"
    )

    # older month in the booking list
    await hass.services.async_call(DOMAIN, "add_transaction", {"source": "acc_ubs", "amount": 5, "date": "2026-10-15"}, blocking=True)
    await hass.async_block_till_done()
    msel = "select.subbudget_booking_list_month"
    assert hass.states.get(msel).attributes["options"] == ["Aktueller Monat", "10.2026"]
    assert val(hass, "sensor.subbudget_bookings") == 2  # Migros + Gym (auto, due today)
    await hass.services.async_call("select", "select_option", {"entity_id": msel, "option": "10.2026"}, blocking=True)
    await hass.async_block_till_done()
    assert val(hass, "sensor.subbudget_bookings") == 1
    assert hass.states.get("sensor.subbudget_bookings").attributes["month"] == "2026-10"
    assert hass.states.get("sensor.ubs_privatkonto_balance").attributes["month"] == "2026-10"

    dash = await hass.services.async_call(DOMAIN, "get_dashboard", {}, blocking=True, return_response=True)
    assert [v["path"] for v in dash["views"]] == ["subbudget", "budget", "fixkosten", "bank-ubs", "bank-kbank"]
    import json
    text = json.dumps(dash)
    assert "None" not in text and "null" not in text, text
    assert "sensor.ubs_privatkonto_balance" in text and "button.subbudget_save_booking" in text
    assert '"attribute": "total_thb"' in text and '"type": "conditional"' in text
    # Budget view: sections, booking table is a plain card (no stack)
    budget = dash["views"][1]
    assert budget["type"] == "sections" and budget["sections"][-1]["column_span"] == 2
    assert "Monat im Griff" not in json.dumps(budget, ensure_ascii=False)
    # overview: balances + to-dos | next payments | gauges + month
    ov = dash["views"][0]
    assert ov["type"] == "sections" and len(ov["sections"]) == 3
    assert ov["sections"][0]["cards"][-2]["type"] == "todo-list"
    assert ov["sections"][0]["cards"][-1]["title"] == "💳 Zahlung bestätigen"
    assert ov["sections"][2]["cards"][-1]["title"] == "📊 Monat im Griff"
    assert "edit_booking" in json.dumps(budget["sections"][2]) and "edit_entry" not in json.dumps(budget["sections"][0])
    # new subscriptions appear in the next payments and in the per-subscription list
    from homeassistant.helpers.template import Template
    nxt = next(c for sec in dash["views"][0]["sections"] for c in sec["cards"] if c.get("title") == "📅 Nächste Zahlungen")
    assert "Gym" in Template(nxt["content"], hass).async_render(strict=True)
    assert "≈" not in nxt["content"] and "Schätzung" not in Template(nxt["content"], hass).async_render(strict=True)
    attrs = hass.states.get("sensor.subbudget_fixed_costs_per_month").attributes
    assert "chf_abos" not in attrs and "abos" not in attrs
    # templates render
    for view in dash["views"]:
        all_cards = [*view.get("cards", []), *(c for sec in view.get("sections", []) for c in sec["cards"])]
        for card in all_cards:
            for c in [card, *card.get("cards", [])]:
                if c["type"] == "markdown":
                    Template(c["content"], hass).async_render(strict=True)


async def test_source_by_entity_id(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN, "set_balance", {"account": "sensor.ubs_privatkonto_balance", "balance": 1234.5}, blocking=True
    )
    await hass.services.async_call(
        DOMAIN, "add_transaction", {"source": "sensor.visa_spent_this_month", "amount": 4.5}, blocking=True
    )
    await hass.async_block_till_done()
    assert val(hass, "sensor.ubs_privatkonto_balance") == 1230.0
    assert val(hass, "sensor.visa_spent_this_month") == 4.5
    # a card sensor is not an account for set_balance
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "set_balance", {"account": "sensor.visa_spent_this_month", "balance": 1}, blocking=True
        )
    assert err.value.translation_key == "unknown_source"
    assert err.value.translation_placeholders == {"value": "sensor.visa_spent_this_month"}
    # message is rendered with the placeholder filled in
    assert "sensor.visa_spent_this_month" in str(err.value), str(err.value)


async def test_fixed_cost_plan(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    freezer.move_to("2026-12-03 08:00:00+00:00")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for data in (
        {"name": "Haushalt", "amount": 70000, "currency": "THB", "start_date": "2026-12-25", "payee": "Fern"},
        {"name": "Krankenkasse", "amount": 53000, "currency": "THB", "interval": "yearly",
         "start_date": "2026-10-15", "auto_advance": False},
        {"name": "Versicherung CH", "amount": 1200, "currency": "CHF", "interval": "yearly", "start_date": "2027-03-01"},
    ):
        await hass.services.async_call(DOMAIN, "add_subscription", data, blocking=True, return_response=True)
        await hass.async_block_till_done()
    st = hass.states.get("sensor.subbudget_fixed_costs_per_month")
    assert st is not None, [s.entity_id for s in hass.states.async_all("sensor")]
    items = {i["name"]: i for i in st.attributes["items"]}
    assert items["Haushalt"]["group"] == "monthly" and items["Haushalt"]["payee"] == "Fern"
    assert items["Haushalt"]["status"] == "open"
    assert items["Krankenkasse"]["months"] == [10] and items["Krankenkasse"]["status"] == "overdue"
    assert items["Versicherung CH"]["months"] == [3] and items["Versicherung CH"]["status"] == "none"
    thb = st.attributes["totals"]["THB"]
    # plus the fixture's Condo (12000 THB yearly, due 1 Dec, not paid) and Netflix (20 CHF monthly)
    assert thb["monthly"] == 70000 and thb["yearly"] == 53000 + 12000
    assert thb["planned_month"] == 70000 + 12000 and thb["planned_year"] == 70000 + 53000 + 12000
    assert thb["paid_year"] == 0
    assert st.attributes["payees"] == {"Fern": {"CHF": 0.0, "THB": 70000.0}}
    # converted (rate 40): THB per year 70000*12 + 53000 + 12000, CHF (20*12 + 1200) * 40
    assert st.attributes["converted"]["THB"]["per_year"] == 840000 + 65000 + 57600
    # mark the overdue yearly item paid -> paid this year
    await hass.services.async_call(DOMAIN, "mark_paid", {"subscription": "Krankenkasse"}, blocking=True)
    await hass.async_block_till_done()
    st = hass.states.get("sensor.subbudget_fixed_costs_per_month")
    items = {i["name"]: i for i in st.attributes["items"]}
    assert items["Krankenkasse"]["status"] == "paid"
    assert st.attributes["totals"]["THB"]["paid_year"] == 53000
    dash = await hass.services.async_call(DOMAIN, "get_dashboard", {}, blocking=True, return_response=True)
    from homeassistant.helpers.template import Template
    view = next(v for v in dash["views"] if v["path"] == "fixkosten")
    md = [
        Template(c["content"], hass).async_render(strict=True)
        for sec in view["sections"] for c in sec["cards"] if c["type"] == "markdown"
    ]
    overview_md = next(m for m in md if "Gesamt in CHF" in m)
    chf_list = next(m for m in md if "CHF\n" in m and "Status" in m)
    thb_list = next(m for m in md if "THB\n" in m and "Status" in m)
    print(overview_md, chf_list, thb_list, sep="\n----\n")
    assert "70'000.00" in overview_md and "Fern" in overview_md
    assert "📺 Netflix" in chf_list and "monatlich" in chf_list and "Krankenkasse" not in chf_list
    assert "→ Fern" in thb_list and ">✅<" in thb_list and "<b>Total</b>" in thb_list
    assert any("Als Nächstes" in json.dumps(c, ensure_ascii=False) for sec in view["sections"] for c in sec["cards"])
    assert all(c["grid_options"] == {"columns": "full"} for sec in view["sections"] if sec.get("column_span", 1) > 1 for c in sec["cards"])
    assert "Posten bearbeiten" in json.dumps(view)
    # rows for table cards; subscriptions are ordinary monthly entries (no separate "Abos" line)
    assert "abos" not in st.attributes
    assert [r["name"] for r in st.attributes["chf_monthly"]] == ["Netflix"]
    assert st.attributes["thb_monthly"][0]["to"] == "Fern"
    assert [r["month"] for r in st.attributes["thb_yearly"]] == ["Okt", "Dez"]
    # enhanced dashboard: flex-table + Mushroom, templates render
    dash = await hass.services.async_call(
        DOMAIN, "get_dashboard", {"style": "enhanced"}, blocking=True, return_response=True
    )
    text = json.dumps(dash)
    assert "custom:flex-table-card" in text and "custom:mushroom-template-card" in text
    assert '"data": "transactions.text"' in text
    overview = dash["views"][0]["sections"][0]["cards"][0]
    tpl = overview["cards"][1]["cards"][1]
    out = Template(tpl["primary"], hass).async_render({"entity": tpl["entity"]}, strict=True)
    assert out.endswith(" THB") and "'" in out, out


async def test_month_overview_and_export(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory, tmp_path
):
    freezer.move_to("2026-12-03 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    hass.config.config_dir = str(tmp_path)
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN, "add_subscription",
        {"name": "Haushalt", "amount": 70000, "currency": "THB", "start_date": "2026-12-25", "payee": "Fern"},
        blocking=True, return_response=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "set_budget", {"currency": "THB", "amount": 100000}, blocking=True)
    await hass.services.async_call(DOMAIN, "set_budget", {"currency": "THB", "amount": 5000, "category": "food"}, blocking=True)
    await hass.services.async_call(DOMAIN, "add_transaction", {"source": "acc_kb", "amount": 3000, "category": "food"}, blocking=True)
    await hass.services.async_call(DOMAIN, "add_transaction", {"source": "acc_kb", "amount": 500, "category": "mobility"}, blocking=True)
    # Condo (12000, due 1 Dec) paid -> its booking counts as fixed, not variable
    await hass.services.async_call(DOMAIN, "mark_paid", {"subscription": "Condo"}, blocking=True)
    await hass.async_block_till_done()

    o = hass.states.get("sensor.thb_budget_used").attributes["month_overview"]
    assert o["fixed_planned"] == 82000 and o["fixed_paid"] == 12000 and o["fixed_open"] == 70000
    assert o["variable"] == 3500
    assert o["free"] == 100000 - 82000 - 3500
    assert o["days_left"] == 29 and o["free_per_day"] == round(14500 / 29, 2)
    cats = {c["category"]: c for c in o["categories"]}
    assert cats["food"]["label"] == "Lebensmittel & Haushalt" and cats["food"]["percent"] == 60.0
    assert cats["mobility"]["budget"] is None
    chf = hass.states.get("sensor.chf_budget_used").attributes["month_overview"]
    # no CHF budget typed in: it follows the plan (recurring CHF expenses per month)
    assert chf["budget"] == float(hass.states.get("number.chf_monthly_budget").state) > 0
    assert hass.states.get("number.chf_monthly_budget").attributes["automatic"] is True
    assert chf["fixed_planned"] == 20 and chf["free"] == chf["budget"] - 20 - chf["variable"]
    assert chf["fixed_paid"] == 0
    # mark paid without booking (balance already includes it): no transaction
    n_tx = len(hass.states.get("sensor.subbudget_bookings").attributes["transactions"])
    await hass.services.async_call(DOMAIN, "mark_paid", {"subscription": "Haushalt", "book": False}, blocking=True)
    await hass.async_block_till_done()
    assert len(hass.states.get("sensor.subbudget_bookings").attributes["transactions"]) == n_tx
    o = hass.states.get("sensor.thb_budget_used").attributes["month_overview"]
    assert o["fixed_paid"] == 82000 and o["variable"] == 3500
    # paid early (due 5 Dec, paid 3 Dec) still counts as paid this month
    await hass.services.async_call(DOMAIN, "mark_paid", {"subscription": "Netflix"}, blocking=True)
    await hass.async_block_till_done()
    chf = hass.states.get("sensor.chf_budget_used").attributes["month_overview"]
    assert chf["fixed_paid"] == 20 and chf["variable"] == 0

    dash = await hass.services.async_call(DOMAIN, "get_dashboard", {}, blocking=True, return_response=True)
    from homeassistant.helpers.template import Template
    card = next(c for sec in dash["views"][0]["sections"] for c in sec["cards"] if c.get("title") == "📊 Monat im Griff")
    out = Template(card["content"], hass).async_render(strict=True)
    assert "Frei diesen Monat** | **14'500.00**" in out, out
    assert "Lebensmittel & Haushalt" in out and "▓▓▓▓▓▓░░░░ 60%" in out
    assert "kein Monatsbudget gesetzt" not in out  # CHF follows the plan
    assert "Monatsbudget (Fixkosten + Alltag) (Ø Fixkosten)" in out
    # help texts are collapsed (one line) instead of taking dashboard space
    dumped = json.dumps(dash, ensure_ascii=False)
    assert dumped.count("<details><summary>ℹ️") >= 3
    assert "Links kommen als Benachrichtigung" not in json.dumps(
        [r for v in dash["views"] for sec in v.get("sections", []) for c in sec["cards"] if c["type"] == "entities" for r in c["entities"]],
        ensure_ascii=False,
    )

    # an export left in the public www folder by v2.6.0 is cleaned up
    legacy = tmp_path / "www" / "subbudget"
    legacy.mkdir(parents=True)
    (legacy / "2026-12-03-abc-subbudget-buchungen.csv").write_text("x")
    res = await hass.services.async_call(DOMAIN, "export", {}, blocking=True, return_response=True)
    assert set(res["files"]) == {"buchungen.csv", "fixkosten.csv", "konten.csv", "daten.json"}
    assert all(u.startswith("/api/subbudget/export/subbudget-2026-12-03-") and "authSig=" in u for u in res["files"].values())
    assert not legacy.exists()
    folder = tmp_path / "subbudget_exports"
    files = sorted(p.name for p in folder.iterdir())
    assert len(files) == 4
    bookings = (folder / "subbudget-2026-12-03-buchungen.csv").read_text(encoding="utf-8")
    assert bookings.startswith("\ufeffDatum;Text;Kategorie") and "Lebensmittel & Haushalt" in bookings
    data = json.loads((folder / "subbudget-2026-12-03-daten.json").read_text(encoding="utf-8"))
    assert len(data["transactions"]) == 4
    # second export replaces the first
    await hass.services.async_call(DOMAIN, "export", {}, blocking=True, return_response=True)
    assert sorted(p.name for p in folder.iterdir()) == files


async def test_export_download_requires_auth(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, hass_client, hass_client_no_auth, tmp_path
):
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    hass.config.config_dir = str(tmp_path)
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    res = await hass.services.async_call(DOMAIN, "export", {}, blocking=True, return_response=True)
    signed = res["files"]["konten.csv"]
    plain = signed.split("?")[0]
    anon = await hass_client_no_auth()
    assert (await anon.get(plain)).status == 401
    resp = await anon.get(signed)
    assert resp.status == 200 and "Kontostand" in await resp.text()
    assert (await anon.get("/local/subbudget/" + plain.rsplit("/", 1)[1])).status == 404
    flag = await anon.get("/subbudget_static/flags/th.svg")
    assert flag.status == 200 and "<svg" in await flag.text()
    client = await hass_client()
    assert (await client.get(plain)).status == 200
    assert (await client.get("/api/subbudget/export/..%2Fsecrets.yaml")).status in (400, 404)
    assert (await client.get("/api/subbudget/export/other.txt")).status == 404


async def test_dashboard_edit(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    freezer.move_to("2026-12-03 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    sel, save, delete = "select.subbudget_edit_entry", "button.subbudget_save_change", "button.subbudget_delete"

    async def call(domain, service, data):
        await hass.services.async_call(domain, service, data, blocking=True)
        await hass.async_block_till_done()

    # nothing chosen -> clear error
    with pytest.raises(ServiceValidationError, match="auswählen"):
        await call("button", "press", {"entity_id": save})

    await call(DOMAIN, "add_transaction", {"source": "acc_ubs", "amount": 20, "description": "Coop", "category": "food"})
    bsel = "select.subbudget_edit_booking"
    opts = hass.states.get(sel).attributes["options"]
    bopts = hass.states.get(bsel).attributes["options"]
    tx_opt = next(o for o in bopts if "Coop" in o)
    abo_opt = next(o for o in opts if "Netflix" in o)
    assert opts[0] == bopts[0] == "– nichts gewählt –" and tx_opt.startswith("📒 03.12. Coop") and abo_opt.startswith("🔁 Netflix")
    assert not any("Coop" in o for o in opts) and not any("Netflix" in o for o in bopts)

    # change a booking: amount and description are prefilled, then edited
    await call("select", "select_option", {"entity_id": bsel, "option": tx_opt})
    assert hass.states.get(bsel).state == tx_opt and hass.states.get(sel).state == "– nichts gewählt –"
    assert val(hass, "number.subbudget_booking_amount") == 20
    assert hass.states.get("text.subbudget_booking_description_name").state == "Coop"
    await call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 25})
    await call("button", "press", {"entity_id": save})
    m = entry.runtime_data
    coop = [t for t in m.transactions if t.description == "Coop"]
    assert len(coop) == 1 and coop[0].amount == 25 and coop[0].category == "food"
    assert hass.states.get(bsel).state == "– nichts gewählt –"
    assert hass.states.get("sensor.subbudget_bookings").attributes["last_saved"]["text"].startswith("Buchung geändert: Coop, 25.00 CHF")

    # change a subscription (amount; same date keeps the schedule)
    sid = next(s for s, sub in m.subscriptions.items() if sub.name == "Netflix")
    due = m.next_due(sid)
    await call("select", "select_option", {"entity_id": sel, "option": abo_opt})
    await call("number", "set_value", {"entity_id": "number.subbudget_booking_amount", "value": 22.9})
    await call("text", "set_value", {"entity_id": "text.subbudget_booking_description_name", "value": "Netflix Premium"})
    await call("button", "press", {"entity_id": save})
    m = entry.runtime_data
    assert m.subscriptions[sid].amount == 22.9 and m.subscriptions[sid].name == "Netflix Premium"
    assert m.next_due(sid) == due
    assert "Abo geändert: Netflix Premium, 22.90" in hass.states.get("sensor.subbudget_bookings").attributes["last_saved"]["text"]

    # delete the booking and the subscription
    opts = hass.states.get(bsel).attributes["options"]
    await call("select", "select_option", {"entity_id": bsel, "option": next(o for o in opts if "Coop" in o)})
    await call("button", "press", {"entity_id": delete})
    m = entry.runtime_data
    assert not [t for t in m.transactions if t.description == "Coop"]
    opts = hass.states.get(sel).attributes["options"]
    await call("select", "select_option", {"entity_id": sel, "option": next(o for o in opts if "Netflix" in o)})
    await call("button", "press", {"entity_id": delete})
    assert sid not in entry.subentries
    assert hass.states.get("sensor.subbudget_bookings").attributes["last_saved"]["text"].startswith("Abo gelöscht: Netflix Premium")


async def test_reminders_to_ntfy(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    """Reminders reach notify entities (ntfy) and legacy notify actions; lead time is set in the dashboard."""
    from pytest_homeassistant_custom_component.common import async_mock_service

    freezer.move_to("2026-12-03 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    hass.states.async_set("notify.ntfy_finanzen", "unknown")
    entity_calls = async_mock_service(hass, "notify", "send_message")
    legacy_calls = async_mock_service(hass, "notify", "mobile_app_phone")
    entry = _entry(notify_action="notify.ntfy_finanzen, notify.mobile_app_phone")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    async def call(domain, service, data):
        await hass.services.async_call(domain, service, data, blocking=True)
        await hass.async_block_till_done()

    def netflix(calls):
        return [c for c in calls if "Netflix" in c.data["message"]]

    # Netflix is due on 05.12. (in 2 days) with 3 days lead time -> no Netflix reminder today
    # (Condo is overdue and not auto-advanced -> reminded on both targets)
    await call("button", "press", {"entity_id": "button.subbudget_check_reminders_now"})
    assert not netflix(entity_calls) and not netflix(legacy_calls)
    assert len(entity_calls) == len(legacy_calls) == 1 and "überfällig" in entity_calls[0].data["message"]
    entity_calls.clear()
    legacy_calls.clear()

    # set 2 days lead time in the dashboard edit card
    sel = "select.subbudget_edit_entry"
    opt = next(o for o in hass.states.get(sel).attributes["options"] if "Netflix" in o)
    await call("select", "select_option", {"entity_id": sel, "option": opt})
    # automatic (card) subscription: no reminder by default
    assert hass.states.get("select.subbudget_reminder").state == "Aus"
    await call("select", "select_option", {"entity_id": "select.subbudget_reminder", "option": "2 Tage vorher"})
    await call("button", "press", {"entity_id": "button.subbudget_save_change"})
    sub = next(s for s in entry.runtime_data.subscriptions.values() if s.name == "Netflix")
    assert sub.reminder_days == 2 and sub.reminders

    await call("button", "press", {"entity_id": "button.subbudget_check_reminders_now"})
    assert len(netflix(entity_calls)) == 1 and len(netflix(legacy_calls)) == 1
    entity_calls[:] = netflix(entity_calls)
    legacy_calls[:] = netflix(legacy_calls)
    assert entity_calls[0].data["entity_id"] in ("notify.ntfy_finanzen", ["notify.ntfy_finanzen"])
    assert "Netflix" in entity_calls[0].data["message"] and "in 2 Tagen" in entity_calls[0].data["message"]
    # automatic one: only a heads-up, no "please pay"
    assert legacy_calls[0].data["title"] == "ℹ️ Automatische Abbuchung"
    assert "automatisch abgebucht von 💳 Visa – in 2 Tagen" in legacy_calls[0].data["message"]

    # test message button
    await call("button", "press", {"entity_id": "button.subbudget_send_test_notification"})
    assert len(entity_calls) == 2 and "Test" in entity_calls[1].data["title"]

    # 0 = reminders off
    opt = next(o for o in hass.states.get(sel).attributes["options"] if "Netflix" in o)
    await call("select", "select_option", {"entity_id": sel, "option": opt})
    await call("select", "select_option", {"entity_id": "select.subbudget_reminder", "option": "Aus"})
    await call("button", "press", {"entity_id": "button.subbudget_save_change"})
    sub = next(s for s in entry.runtime_data.subscriptions.values() if s.name == "Netflix")
    assert not sub.reminders


async def test_booking_list_filter(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer: FrozenDateTimeFactory):
    """Booking list can be narrowed to one account (incl. its cards); corrections are marked, not summed."""
    freezer.move_to("2026-12-03 08:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    aioclient_mock.get(RATE_API_URL, json={"rates": {"THB": 40.0}})
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    async def call(domain, service, data):
        await hass.services.async_call(domain, service, data, blocking=True)
        await hass.async_block_till_done()

    await call(DOMAIN, "add_transaction", {"source": "acc_ubs", "amount": 20, "description": "Coop"})
    await call(DOMAIN, "add_transaction", {"source": "card_visa", "amount": 10, "description": "Kino"})
    await call(DOMAIN, "add_transaction", {"source": "acc_kb", "amount": 500, "description": "7-Eleven"})
    await call(DOMAIN, "add_transaction", {"source": "acc_ubs", "amount": 9000, "entry_type": "income", "category": "other"})
    await call(DOMAIN, "set_balance", {"account": "sensor.kbank_privatkonto_balance", "balance": 30000})

    lst, flt = "sensor.subbudget_bookings", "select.subbudget_booking_list_account"
    txs = hass.states.get(lst).attributes["transactions"]
    assert len(txs) == 5
    assert {t["kind"] for t in txs} == {"booking", "adjustment"}
    assert any(t["text"] == "Sonstige Einnahmen" for t in txs)

    opts = hass.states.get(flt).attributes["options"]
    assert opts[0] == "Alle Konten & Karten" and hass.states.get(flt).state == opts[0]
    ubs = next(o for o in opts if o.startswith("UBS"))
    await call("select", "select_option", {"entity_id": flt, "option": ubs})
    txs = hass.states.get(lst).attributes["transactions"]
    assert sorted(t["text"] for t in txs) == ["Coop", "Kino", "Sonstige Einnahmen"]
    assert hass.states.get(lst).state == "3"
    # the edit list follows the filter
    bopts = hass.states.get("select.subbudget_edit_booking").attributes["options"]
    assert not any("7-Eleven" in o for o in bopts) and any("Kino" in o for o in bopts)

    await call("select", "select_option", {"entity_id": flt, "option": "Alle Konten & Karten"})
    assert hass.states.get(lst).state == "5"

    from custom_components.subbudget.dashboard import build_dashboard
    cfg = json.dumps(build_dashboard(hass, entry.runtime_data), ensure_ascii=False)
    assert "select.subbudget_booking_list_account" in cfg and "Einnahmen" in cfg and "Saldo-Korrektur" in cfg
    assert "test_notification" not in cfg
