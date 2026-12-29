"""Lovelace dashboard generator (overview, budget & input, one view per bank).

Only built-in cards are used. Entity ids are looked up in the entity registry,
so the result fits whatever ids Home Assistant generated (language, renames).
"""

from __future__ import annotations

import re
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify

from .export import FLAGS_URL
from .const import CONF_NOTIFY_ACTION, CURRENCIES, DOMAIN, INTERVAL_LABELS_DE
from .entity import ACCOUNT_TOTAL
from .manager import SubBudgetManager


class _Ids:
    def __init__(self, hass: HomeAssistant, manager: SubBudgetManager) -> None:
        self._reg = er.async_get(hass)
        self._entry_id = manager.entry.entry_id

    def get(self, platform: str, scope: str, key: str) -> str | None:
        return self._reg.async_get_entity_id(platform, DOMAIN, f"{self._entry_id}_{scope}_{key}")

    def hub(self, platform: str, key: str) -> str | None:
        return self.get(platform, "hub", key)

    def cur(self, platform: str, currency: str, key: str) -> str | None:
        return self.get(platform, f"account_{currency.lower()}", key)


def _help(summary: str, lines: list[str]) -> str:
    """Collapsed help: one line on the dashboard, details on tap."""
    body = "\n".join(f"- {line}" for line in lines)
    return f"<details><summary>ℹ️ {summary}</summary>\n\n{body}\n\n</details>"


def _entities(title: str | None, rows: list[Any], **extra: Any) -> dict[str, Any] | None:
    rows = [r for r in rows if r]
    if not rows:
        return None
    return {"type": "entities", **({"title": title} if title else {}), "entities": rows, **extra}


def _row(entity_id: str | None, name: str) -> dict[str, Any] | None:
    """Entities-card row with a German label (instead of the entity name)."""
    return {"entity": entity_id, "name": name} if entity_id else None


def _press(
    entity_id: str | None, name: str, label: str, icon: str = "mdi:content-save", confirm: str | None = None
) -> dict[str, Any] | None:
    """Button row that presses a button entity, with a readable label."""
    if not entity_id:
        return None
    action: dict[str, Any] = {
        "action": "perform-action",
        "perform_action": "button.press",
        "target": {"entity_id": entity_id},
    }
    if confirm:
        action["confirmation"] = {"text": confirm}
    return {"type": "button", "name": name, "icon": icon, "action_name": label, "tap_action": action}


def _pay_card(ids: Any) -> dict[str, Any] | None:
    """Confirm an open payment: the expected amount is filled in, check and correct it, then book."""
    return _entities(
        "💳 Zahlung bestätigen",
        [
            _row(ids.hub("select", "pay_entry"), "Offene Zahlung"),
            _row(ids.hub("number", "form_amount"), "Betrag (stimmt er?)"),
            _row(ids.hub("select", "pay_source"), "Konto / Karte"),
            _row(ids.hub("date", "form_date"), "Bezahlt am"),
            _press(
                ids.hub("button", "save_payment"), "Bezahlt buchen", "Buchen", "mdi:cash-check",
                confirm="Stimmen Betrag und Konto? Es wird so gebucht und die Zahlung abgehakt.",
            ),
        ],
    )


def _edit_card(ids: Any, title: str, booking: bool = False) -> dict[str, Any] | None:
    """Pick a fixed cost (or a booking), change the fields, save or delete."""
    rows = (
        [
            _row(ids.hub("select", "edit_booking"), "Buchung auswählen"),
            _row(ids.hub("select", "form_entry_type"), "Art (Ausgabe / Einnahme)"),
            _row(ids.hub("number", "form_amount"), "Betrag"),
            _row(ids.hub("select", "form_currency"), "Währung"),
            _row(ids.hub("text", "form_description"), "Beschreibung"),
            _row(ids.hub("date", "form_date"), "Datum"),
            _row(ids.hub("switch", "form_special"), "⭐ Sonderausgabe (nicht im Monatsbudget)"),
        ]
        if booking
        else [
            _row(ids.hub("select", "edit_target"), "Posten auswählen"),
            _row(ids.hub("number", "form_amount"), "Betrag"),
            _row(ids.hub("text", "form_description"), "Name"),
            _row(ids.hub("date", "form_date"), "Nächste Fälligkeit"),
            _row(ids.hub("select", "form_interval"), "Intervall"),
            _row(ids.hub("select", "form_mode"), "Ausführung"),
            _row(ids.hub("select", "form_reminder"), "Erinnerung"),
        ]
    )
    return _entities(
        title,
        [
            *rows,
            _row(ids.hub("select", "form_source"), "Konto / Karte"),
            _row(ids.hub("select", "form_category"), "Kategorie"),
            _press(ids.hub("button", "save_edit"), "Änderung speichern", "Speichern", "mdi:content-save-edit"),
            _press(
                ids.hub("button", "delete_edit"), "Löschen", "Löschen", "mdi:delete",
                "Den gewählten Eintrag wirklich löschen?",
            ),
        ],
    )


_NUM_JS = "Number(x).toLocaleString('de-CH', {minimumFractionDigits: 2, maximumFractionDigits: 2})"


def _only(entity_id: str) -> dict[str, str]:
    return {"include": f"^{re.escape(entity_id)}$"}


def _flex_tx(entity_id: str, title: str | None = None) -> dict[str, Any]:
    """flex-table-card listing the ``transactions`` attribute of a sensor."""
    card: dict[str, Any] = {
        "type": "custom:flex-table-card",
        "entities": _only(entity_id),
        "sort_by": "date-",
        "display_footer": True,
        "columns": [
            {"name": "Datum", "id": "date", "data": "transactions.date", "sort_unmodified": True,
             "modify": "x.substr(8,2) + '.' + x.substr(5,2) + '.' + x.substr(0,4)", "footer_type": "text", "footer_text": "Total"},
            {"name": "Text", "data": "transactions.text"},
            {"name": "Konto / Karte", "data": "transactions.via"},
            {"name": "Betrag", "data": "transactions.signed_amount", "align": "right", "sort_unmodified": True,
             "modify": _NUM_JS, "footer_type": "sum", "footer_modify": _NUM_JS},
            {"name": "", "data": "transactions.currency"},
        ],
    }
    if title:
        card["title"] = title
    return card


def _flex_fixed(entity_id: str, currency: str, group: str, title: str) -> dict[str, Any]:
    """flex-table-card for one currency's yearly or monthly fixed costs."""
    key = f"{currency.lower()}_{group}"
    columns: list[dict[str, Any]] = []
    if group == "yearly":
        columns += [
            {"id": "sort", "data": f"{key}.sort", "hidden": True},
            {"name": "Monat", "data": f"{key}.month", "footer_type": "text", "footer_text": "Total pro Jahr"},
        ]
    columns += [
        {"name": "Posten", "data": f"{key}.name",
         **({} if group == "yearly" else {"footer_type": "text", "footer_text": "Total pro Monat"})},
        {"name": f"Betrag {currency}", "data": f"{key}.amount", "align": "right", "sort_unmodified": True,
         "modify": _NUM_JS, "footer_type": "sum", "footer_modify": _NUM_JS},
        {"name": "An / von", "data": f"{key}.to"},
        {"name": "", "data": f"{key}.status", "align": "center"},
    ]
    return {
        "type": "custom:flex-table-card",
        "title": title,
        "entities": _only(entity_id),
        "display_footer": True,
        **({"sort_by": "sort+"} if group == "yearly" else {}),
        "columns": columns,
    }


_SWISS = "{{ '{:,.2f}'.format(%s) | replace(',', \"'\") }}"


def _balance_md(rows: list[tuple[str, str, str]]) -> str:
    """Two-column HTML table: label | amount (Swiss format, 2 decimals) + unit.

    Each row is (label, Jinja expression for the number, unit).
    """
    body = "".join(
        f'<tr><td>{label}</td><td align="right">' + _SWISS % expr + f" {unit}</td></tr>"
        for label, expr, unit in rows
    )
    return f'<table width="100%">{body}</table>'


def _mushroom_balances(m: SubBudgetManager, ids: Any, net_worth: str | None, acc_balance: Any) -> dict[str, Any]:
    """Balances as Mushroom cards: totals on top, then one grid per bank."""
    fmt = "{{ '{:,.2f}'.format(state_attr(entity, '%s') or 0) | replace(',', \"'\") }} %s"
    cards: list[Any] = [{"type": "heading", "heading": "💰 Kontostände"}]
    if net_worth:
        cards.append(
            {
                "type": "grid",
                "columns": 2,
                "square": False,
                "cards": [
                    {
                        "type": "custom:mushroom-template-card",
                        "entity": net_worth,
                        "primary": fmt % (f"total_{cur.lower()}", cur),
                        "secondary": "Gesamt (umgerechnet)",
                        "icon": "mdi:cash-multiple",
                        "color": "green" if cur == "CHF" else "teal",
                        "tap_action": {"action": "more-info"},
                    }
                    for cur in CURRENCIES
                ],
            }
        )
    for bank in m.banks.values():
        accounts = [
            eid for a in m.accounts.values() if a.bank_id == bank.id and (eid := acc_balance(a.id))
        ]
        if not accounts:
            continue
        cards.append({"type": "heading", "heading": bank.name, "heading_style": "subtitle"})
        cards.append(
            {
                "type": "grid",
                "columns": 2,
                "square": False,
                "cards": [
                    {
                        # template card: Swiss number format (1'234.50) whatever the HA locale
                        "type": "custom:mushroom-template-card",
                        "entity": eid,
                        "primary": _SWISS % "states(entity) | float(0)" + f" {m.accounts[aid].currency}",
                        "secondary": m.accounts[aid].name,
                        "icon": "mdi:bank",
                        "color": "blue" if m.accounts[aid].currency == "CHF" else "amber",
                        "tap_action": {"action": "more-info"},
                    }
                    for aid in (a.id for a in m.accounts.values() if a.bank_id == bank.id)
                    if (eid := acc_balance(aid))
                ],
            }
        )
    if rate := ids.hub("sensor", "exchange_rate"):
        cards.append(
            {"type": "custom:mushroom-entity-card", "entity": rate, "name": "Kurs CHF → THB",
             "icon": "mdi:swap-horizontal", "icon_color": "grey"}
        )
    return {"type": "vertical-stack", "cards": cards}


def _settle_card(ids: Any, m: Any, card: Any, open_id: str) -> list[Any]:
    """Form + check for the monthly bill of a card with its own balance."""
    others = [c.name for cid, c in m.cards.items() if cid != card.id and m.card_root(cid) == card.id]
    cover = f" (inkl. {', '.join(others)})" if others else ""
    form = _entities(
        f"💳 {card.name}-Abrechnung",
        [
            _row(ids.hub("select", "form_source"), f"Konto / Karte (= {card.name})"),
            _row(ids.hub("number", "form_amount"), "Rechnungsbetrag"),
            _row(ids.hub("date", "form_date"), "Abbuchungsdatum"),
            _press(
                ids.hub("button", "settle_card"), "Kartenabrechnung buchen", "Buchen", "mdi:credit-card-check",
                confirm=f"Rechnung für {card.name} jetzt vom Konto abbuchen?",
            ),
        ],
    )
    check = {
        "type": "markdown",
        "content": (
            "{% macro f(x) %}{{ '{:,.2f}'.format(x or 0) | replace(',', \"'\") }}{% endmacro %}"
            f"{{% set p = state_attr('{open_id}', 'preview') or {{}} %}}"
            f"{{% set last = state_attr('{open_id}', 'last_settlement') %}}"
            "| | |\n|:--|--:|\n"
            f"| Erfasst{cover} | {{{{ f(p.recorded) }}}} {{{{ p.currency }}}} |\n"
            "{% if p.bill is not none %}| Rechnung | {{ f(p.bill) }} {{ p.currency }} |\n"
            "| **Differenz** | **{{ f(p.difference) }} {{ p.currency }}** "
            "{% if p.difference > 0 %}⚠️{% elif p.difference < 0 %}⏳{% else %}✅{% endif %} |\n{% endif %}"
            "{% if last %}| Letzte Abrechnung | {{ last[8:10] }}.{{ last[5:7] }}.{{ last[:4] }} |\n{% endif %}"
            "\n<details><summary>ℹ️ So geht die Abrechnung</summary>\n\n"
            f"- Kartenkäufe sammeln sich auf {card.name}, das Konto wird erst am Abbuchungstag belastet.\n"
            f"- Konto / Karte = {card.name}, Rechnungsbetrag eintippen: oben siehst du erfasst vs. Rechnung.\n"
            "- ✅ stimmt · ⚠️ Rechnung höher: Differenz wird als Ausgabe gebucht (nicht erfasste Käufe, Gebühren)"
            " · ⏳ Rechnung tiefer: der Rest bleibt für die nächste Rechnung offen.\n"
            "- *Buchen* bucht eine ↔️ Umbuchung Konto → Karte (zählt nicht doppelt ins Budget).\n\n</details>"
        ),
    }
    return [form, check]


def _transfer_card(ids: Any, m: Any) -> dict[str, Any] | None:
    """Form for a transfer between two own accounts (same or another bank)."""
    if len(m.accounts) < 2:
        return None
    multi = len({a.currency for a in m.accounts.values()}) > 1
    return _entities(
        "↔️ Umbuchung zwischen eigenen Konten",
        [
            _row(ids.hub("select", "form_source"), "Von Konto"),
            _row(ids.hub("select", "form_transfer_to"), "Nach Konto"),
            _row(ids.hub("number", "form_amount"), "Betrag"),
            _row(ids.hub("number", "form_received"), "Gutschrift (nur andere Währung, 0 = Kurs)") if multi else None,
            _row(ids.hub("date", "form_date"), "Datum"),
            _press(
                ids.hub("button", "save_transfer"), "Umbuchung buchen", "Buchen", "mdi:bank-transfer",
                confirm="Umbuchung jetzt buchen?",
            ),
        ],
    )


def _month_heading(entity_id: str) -> str:
    """Bold "Monat MM.YYYY" line from the sensor's ``month`` attribute."""
    return (
        f"{{% set mo = state_attr('{entity_id}', 'month') or '' %}}"
        "{% if mo %}**{{ mo[5:7] }}.{{ mo[0:4] }}**\n\n{% endif %}"
    )


def _tx_table(entity_id: str, empty: str = "Keine Buchungen.") -> str:
    """Full-width HTML table of the ``transactions`` attribute of a sensor.

    Totals per currency count real bookings only (expenses and income separately);
    balance corrections (⚙️) and own transfers (↔️) are listed but left out.
    """
    num = "{{ '{:,.2f}'.format(@X) | replace(',', \"'\") }}"
    sel = "txs | selectattr('currency', 'eq', cur) | selectattr('kind', 'eq', 'booking') | map(attribute='signed_amount')"
    return (
        f"{{% set txs = state_attr('{entity_id}', 'transactions') or [] %}}"
        "{% set mark = {'adjustment': '⚙️ ', 'transfer': '↔️ '} %}"
        '{% if txs %}<table width="100%"><tr><th align="left">Datum</th><th align="left">Text</th>'
        '<th align="left">Konto / Karte</th><th align="right">Betrag</th><th align="left"></th></tr>'
        "{% for t in txs | sort(attribute='date', reverse=true) %}"
        "<tr><td>{{ t.date[8:10] }}.{{ t.date[5:7] }}.{{ t.date[:4] }}</td>"
        "<td>{{ '⭐ ' if t.get('special') else mark.get(t.get('kind'), '') }}{{ t.get('text') or t.get('description') or t.category }}</td>"
        "<td>{{ t.get('via') or t.get('card') or t.get('account') or '–' }}</td>"
        '<td align="right">' + num.replace("@X", "t.signed_amount") + "</td><td>{{ t.currency }}</td></tr>{% endfor %}"
        "{% for cur in txs | map(attribute='currency') | unique | sort %}"
        f"{{% set vals = {sel} | list %}}"
        "{% set out = vals | select('lt', 0) | sum %}{% set inc = vals | select('gt', 0) | sum %}"
        "{% if out %}<tr><td><b>Ausgaben</b></td><td></td><td></td>"
        '<td align="right"><b>' + num.replace("@X", "out") + "</b></td><td><b>{{ cur }}</b></td></tr>{% endif %}"
        "{% if inc %}<tr><td><b>Einnahmen</b></td><td></td><td></td>"
        '<td align="right"><b>' + num.replace("@X", "inc") + "</b></td><td><b>{{ cur }}</b></td></tr>{% endif %}"
        "{% endfor %}</table>"
        "{% if txs | rejectattr('kind', 'eq', 'booking') | list %}\n\n"
        + _help("Symbole", ["⚙️ Saldo-Korrektur · ↔️ Überweisung zwischen eigenen Konten: in der Liste, aber nicht in den Summen."])
        + "{% endif %}"
        f"{{% else %}}{empty}{{% endif %}}"
    )


def build_dashboard(
    hass: HomeAssistant, manager: SubBudgetManager, style: str = "basic"
) -> dict[str, Any]:
    """Return a Lovelace config ``{"title", "views"}`` for the current setup.

    ``style="enhanced"`` uses the HACS cards flex-table-card (tables) and
    Mushroom (balances); ``basic`` sticks to core cards.
    """
    enhanced = style == "enhanced"
    ids = _Ids(hass, manager)
    m = manager

    def acc_balance(acc_id: str) -> str | None:
        return ids.get("sensor", acc_id, "balance")

    # ------------------------------------------------------------ overview
    net_worth = ids.hub("sensor", "net_worth")
    balances: list[Any] = [
        {
            "type": "attribute",
            "entity": net_worth,
            "attribute": f"total_{cur.lower()}",
            "name": f"Gesamt (umgerechnet, {cur})",
            "suffix": cur,
        }
        for cur in CURRENCIES
    ]
    for bank in m.banks.values():
        balances.append({"type": "section", "label": bank.name})
        balances += [
            {"entity": acc_balance(a.id), "name": f"{a.name} ({a.currency})"}
            for a in m.accounts.values()
            if a.bank_id == bank.id
        ]
    balances.append({"type": "section", "label": "Kurs"})
    balances.append({"entity": ids.hub("sensor", "exchange_rate"), "name": "CHF → THB"})
    balances = [b for b in balances if b.get("type") == "section" or b.get("entity")]

    upcoming_md = (
        "{% set ns = namespace(rows=[]) %}"
        "{% for e in integration_entities('subbudget') | select('match', 'sensor[.].*_next_payment$') %}"
        "{% set s = states[e] %}{% if s and s.state not in ['unknown','unavailable'] %}"
        "{% set ns.rows = ns.rows + [s] %}{% endif %}{% endfor %}"
        "{% set rows = ns.rows | sort(attribute='state') %}"
        "{% if rows %}| Fällig | Was | Betrag | Art |\n|:--|:--|--:|:--|\n"
        "{% for s in rows[:12] %}{% set a = s.attributes %}{% set auto = a.get('mode') == 'auto' %}"
        "| {{ s.state[8:10] }}.{{ s.state[5:7] }}.{{ s.state[:4] }} "
        "{% if not auto and a.days_until < 0 %}⚠️{% elif not auto and a.days_until <= 3 %}⏰{% endif %} | "
        "{{ a.name }}{{ ' 📺' if a.get('abo') }} | "
        + _SWISS % "a.amount" + " {{ a.currency }} | "
        # No estimate marks here: real amounts get entered as bookings anyway.
        "{{ (a.get('badge') or a.get('paid_from') or '–')" + _NO_ESTIMATE + " }} |\n{% endfor %}"
        "\n\n" + _help("Symbole", [
            "🔄 wird automatisch abgebucht · ✋ selbst zahlen und erfassen",
            "📺 Abo · ⏰ bald fällig · ⚠️ überfällig",
        ]) + 
        "{% else %}Keine anstehenden Zahlungen.{% endif %}"
    )

    gauges = []
    for key, name in [*((c, c) for c in CURRENCIES), (ACCOUNT_TOTAL, "Gesamt")]:
        eid = ids.cur("sensor", key, "budget_used")
        if eid:
            # Hidden while no budget is set (state unknown) instead of an error.
            gauges.append(
                {
                    "type": "conditional",
                    "conditions": [
                        {"condition": "state", "entity": eid, "state_not": "unknown"},
                        {"condition": "state", "entity": eid, "state_not": "unavailable"},
                    ],
                    "card": {
                        "type": "gauge",
                        "entity": eid,
                        "name": f"Budget {name}",
                        "min": 0,
                        "max": 120,
                        "severity": {"green": 0, "yellow": 80, "red": 100},
                    },
                }
            )

    budget_md = _budget_markdown(ids)

    def _section(cards: list[Any], **extra: Any) -> dict[str, Any] | None:
        cards = [c for c in cards if c]
        return {"type": "grid", **extra, "cards": cards} if cards else None

    # Three fixed columns: balances + to-dos | next payments | budget gauges + month.
    overview = {
        "title": "Übersicht",
        "path": "subbudget",
        "type": "sections",
        "max_columns": 3,
        "sections": [
            sec
            for sec in [
                _section([
                    _mushroom_balances(m, ids, net_worth, acc_balance)
                    if enhanced
                    else _entities("💰 Kontostände", balances, state_color=False),
                    {"type": "todo-list", "entity": ids.hub("todo", "open_payments"), "title": "✅ Zu erledigen"}
                    if ids.hub("todo", "open_payments") else None,
                    _pay_card(ids),
                ]),
                _section([{"type": "markdown", "title": "📅 Nächste Zahlungen", "content": upcoming_md}]),
                _section([
                    {"type": "horizontal-stack", "cards": gauges} if gauges else None,
                    {"type": "markdown", "title": "📊 Monat im Griff", "content": budget_md},
                ]),
            ]
            if sec
        ],
    }

    # -------------------------------------------------- budget & input
    form = _entities(
        "✍️ Neu erfassen",
        [
            _row(ids.hub("select", "form_source"), "Konto / Karte"),
            _row(ids.hub("select", "form_entry_type"), "Art (Ausgabe / Einnahme)"),
            _row(ids.hub("number", "form_amount"), "Betrag"),
            _row(ids.hub("select", "form_currency"), "Währung"),
            _row(ids.hub("select", "form_recent"), "Letzte Beschreibungen"),
            _row(ids.hub("select", "form_category"), "Kategorie"),
            _row(ids.hub("text", "form_description"), "Beschreibung"),
            _row(ids.hub("date", "form_date"), "Datum"),
            _row(ids.hub("switch", "form_special"), "⭐ Sonderausgabe (nicht im Monatsbudget)"),
            _press(ids.hub("button", "save_booking"), "Buchung speichern", "Speichern"),
            *(
                [
                    {"type": "section", "label": "Als Umbuchung (Konto → eigenes Konto)"},
                    _row(ids.hub("select", "form_transfer_to"), "Nach Konto"),
                    _row(ids.hub("number", "form_received"), "Gutschrift (nur andere Währung, 0 = Kurs)"),
                    _press(ids.hub("button", "save_transfer"), "Umbuchung buchen", "Buchen", "mdi:bank-transfer"),
                ]
                if len(m.accounts) > 1
                else []
            ),
            {"type": "section", "label": "Als Fixkosten-Posten"},
            _row(ids.hub("select", "form_interval"), "Intervall"),
            _row(ids.hub("select", "form_mode"), "Ausführung"),
            _row(ids.hub("select", "form_reminder"), "Erinnerung"),
            _press(ids.hub("button", "save_subscription"), "Als Abo / Fixkosten speichern", "Speichern"),
        ],
    )
    budgets = _entities(
        "🎯 Monatsbudgets (Obergrenzen)",
        [
            *(_row(ids.cur("number", c, "monthly_budget"), f"Gesamtbudget {c} pro Monat") for c in CURRENCIES),
            {"type": "section", "label": "Pro Kategorie"},
            _row(ids.hub("select", "budget_currency"), "Währung"),
            _row(ids.hub("select", "budget_category"), "Kategorie"),
            _row(ids.hub("number", "budget_amount"), "Betrag pro Monat"),
            _press(ids.hub("button", "save_budget"), "Kategorie-Budget speichern", "Speichern"),
        ],
    )
    tx_sensor = ids.hub("sensor", "transactions_this_month")
    saved_md = (
        f"{{% set ls = state_attr('{tx_sensor}', 'last_saved') %}}"
        "{% if ls %}✅ **Gespeichert** ({{ ls.time }}): {{ ls.text }}"
        "{% endif %}\n\n"
        + _help("Hilfe zum Erfassen", [
            "**Buchung:** Konto, Betrag, Beschreibung, Datum → *Buchung speichern*. Danach steht oben, was gespeichert wurde, und das Formular leert sich.",
            "**Letzte Beschreibungen:** übernimmt Text, Kategorie, Art und Konto, damit dieselbe Firma immer gleich heißt.",
            "**⭐ Sonderausgabe:** für Einmaliges wie Autokauf oder Renovation. Der Kontostand sinkt, das Monatsbudget bleibt unberührt.",
            "**Umbuchung:** Konto = Von-Konto, Betrag, *Nach Konto* → *Umbuchung buchen*. Zählt nicht ins Budget (↔️). Bei anderer Währung Gutschrift eintippen, sonst rechnet der Kurs.",
            "**Fixkosten-Posten:** Beschreibung = Name, Datum = erste Fälligkeit, dazu Intervall, Ausführung und Erinnerung → *Als Abo / Fixkosten speichern*.",
            "**Gesamtbudget:** rechnet sich aus den Fixkosten (jährliche durch 12). Eigene Zahl eintippen = fest, 0 = wieder automatisch.",
            "**Kategorie-Budget:** Betrag 0 entfernt es.",
            "**Export:** Links kommen als Benachrichtigung (1 Stunde gültig). Gesichert ist alles auch im HA-Backup.",
            "**Ändern oder löschen:** Fixkosten im Tab *Fixkosten*, Buchungen oben rechts (✏️ Buchung ändern / löschen).",
        ])
        if tx_sensor else None
    )
    export_card = _entities(
        "💾 Sichern & Exportieren",
        [
            _press(ids.hub("button", "export"), "Export erstellen (CSV/JSON)", "Exportieren"),
        ]
        if ids.hub("button", "export") else [],
    )

    planning = {
        "title": "Budget & Erfassung",
        "path": "budget",
        "type": "sections",
        "max_columns": 3,
        "sections": [
            sec
            for sec in [
                _section([form, {"type": "markdown", "content": saved_md} if saved_md else None]),
                _section([
                    budgets,
                    {"type": "markdown", "content": BUDGET_HINT} if budgets else None,
                    export_card,
                ]),
                # Third column at the top, so it is visible without scrolling.
                _section([_edit_card(ids, "✏️ Buchung ändern / löschen", booking=True)]),
                _section(
                    [
                        {"type": "heading", "heading": "📒 Buchungen"},
                        _entities(None, [
                            _row(ids.hub("select", "booking_month"), "Monat"),
                            _row(ids.hub("select", "booking_filter"), "Konto / Karte"),
                        ]),
                        # Plain markdown here: flex-table-card showed "Configuration error" in this tab.
                        {"type": "markdown", "content": _tx_table(tx_sensor)},
                    ],
                    column_span=2,
                )
                if tx_sensor
                else None,
            ]
            if sec
        ],
    }

    # -------------------------------------------------------- fixed costs
    fixed = ids.hub("sensor", "fixed_costs")
    notify_label = (
        m.entry.options.get(CONF_NOTIFY_ACTION)
        or "nichts eingestellt (Integration → Konfigurieren → Benachrichtigungs-Ziel)"
    )
    fixed_view = (
        {
            "title": "Fixkosten",
            "path": "fixkosten",
            "type": "sections",
            "max_columns": 3,
            "sections": [
                # Row 1: totals + next payments (wide), editing (narrow)
                {
                    "type": "grid",
                    "column_span": 2,
                    "cards": [c for c in [
                        {"type": "markdown", "title": "📆 Fixkosten im Überblick", "content": _fixed_overview(fixed)},
                        {"type": "markdown", "title": "📅 Als Nächstes fällig", "content": _fixed_next(fixed)},
                        _entities(
                            "🔔 Erinnerungen",
                            [_press(ids.hub("button", "check_reminders"), "Fällige jetzt prüfen", "Prüfen", "mdi:bell-check")]
                            if ids.hub("button", "check_reminders") else [],
                        ),
                        {"type": "markdown", "content": _help("Wie Erinnerungen funktionieren", [
                            f"Push an: {notify_label}",
                            "🔄 **Automatisch:** wird am Fälligkeitstag selbst verbucht, ohne Meldung (einschaltbar: dann ein einmaliger Hinweis).",
                            "✋ **Manuell** / 🧾 **Schätzung:** Erinnerung am Fälligkeitstag (oder X Tage vorher) und täglich, bis abgehakt.",
                            "🧾 **Schätzung:** echten Betrag als Buchung erfassen (Text = Name des Postens), dann abhaken.",
                            "Erinnerung und Ausführung stellst du pro Posten unter *Posten bearbeiten* ein.",
                        ])},
                    ] if c],
                },
                _section([
                    _edit_card(ids, "✏️ Posten bearbeiten"),
                    {"type": "markdown", "content": saved_md} if saved_md else None,
                ]),
                # Then one full-width list per currency
                *(
                    {
                        "type": "grid",
                        "column_span": 3,
                        "cards": [{"type": "markdown", "content": _fixed_list(fixed, cur)}],
                    }
                    for cur in CURRENCIES
                ),
            ],
        }
        if fixed
        else None
    )

    # ----------------------------------------------------------- per bank
    bank_views = []
    for bank in m.banks.values():
        cards: list[Any] = []
        settle_cards: list[list[Any]] = []
        accounts = [a for a in m.accounts.values() if a.bank_id == bank.id]
        bank_total = ids.get("sensor", bank.id, "bank_balance")
        currencies = sorted({a.currency for a in accounts}) or list(CURRENCIES)
        rows: list[tuple[str, str, str]] = []
        if bank_total:
            rows += (
                [("<b>Gesamt</b>", f"states('{bank_total}') | float(0)", currencies[0])]
                if len(currencies) == 1
                else [
                    ("<b>Gesamt</b> (umgerechnet)", f"state_attr('{bank_total}', 'total_{cur.lower()}') | float(0)", cur)
                    for cur in currencies
                ]
            )
        for a in accounts:
            if eid := acc_balance(a.id):
                rows.append((a.name, f"states('{eid}') | float(0)", a.currency))
            for card in (c for c in m.cards.values() if c.account_id == a.id):
                if cid := ids.get("sensor", card.id, "card_spent_this_month"):
                    rows.append((f"💳 {card.name}, Monat", f"states('{cid}') | float(0)", m.source_currency(card.id) or a.currency))
                if oid := ids.get("sensor", card.id, "card_open_balance"):
                    rows.append((f"💳 {card.name}, offen bis Abrechnung", f"states('{oid}') | float(0)", m.source_currency(card.id) or a.currency))
        # Layout: bookings left and wide (2 columns), totals + month right.
        bookings: list[Any] = []
        for a in accounts:
            if eid := acc_balance(a.id):
                bookings.append(
                    _flex_tx(eid, f"{a.name}: Buchungen")
                    if enhanced
                    else {
                        "type": "markdown",
                        "title": f"{a.name}: Buchungen",
                        "content": _month_heading(eid) + _tx_table(eid),
                    }
                )
        # Cards with their own balance: open bookings + monthly bill.
        for a in accounts:
            for card in (c for c in m.cards.values() if c.account_id == a.id):
                if not (oid := ids.get("sensor", card.id, "card_open_balance")):
                    continue
                bookings.append(
                    _flex_tx(oid, f"💳 {card.name}: offen bis Abrechnung")
                    if enhanced
                    else {"type": "markdown", "title": f"💳 {card.name}: offen bis Abrechnung", "content": _tx_table(oid)}
                )
                settle_cards.append(_settle_card(ids, m, card, oid))
        if rows:
            cards.append({"type": "markdown", "title": f"🏦 {bank.name}", "content": _balance_md(rows)})
        if transfer := _transfer_card(ids, m):
            cards.append(transfer)
        cards.extend(c for sc in settle_cards for c in sc if c)
        # Month picker sits under the totals so the left column holds only bookings.
        if c := _entities(
            "📅 Monat",
            [_row(ids.hub("select", "booking_month"), "Buchungen anzeigen für")],
        ):
            cards.append(c)
        sections = []
        if bookings:
            sections.append({"type": "grid", "column_span": 2, "cards": bookings})
        if cards:
            sections.append({"type": "grid", "cards": cards})
        bank_views.append(
            {
                "title": bank.name,
                "path": f"bank-{slugify(bank.name)}",
                "type": "sections",
                "max_columns": 3,
                "sections": sections,
            }
        )

    views = [v for v in (overview, planning, fixed_view, *bank_views) if v]
    # Cards in a wider section would otherwise take only one column of it.
    for view in views:
        for sec in view.get("sections", []):
            if sec.get("column_span", 1) > 1:
                for card in sec["cards"]:
                    card.setdefault("grid_options", {"columns": "full"})
    return {"title": "SubBudget", "views": views}


# Lists of upcoming payments show estimated entries like manual ones.
_NO_ESTIMATE = " | replace('🧾 Schätzung', '✋ Manuell') | replace('🧾 Ø echte Zahlungen', '✋ Manuell')"
BUDGET_HINT = (
    "ℹ️ Budgets sind Obergrenzen zum Ausgeben, keine Zahlungen. "
    "Fixkosten erfasst du links unter *Als Fixkosten-Posten*."
)
_FMT = "{{% macro f(x) %}}{{{{ '{{:,.2f}}'.format(x or 0) | replace(',', \"'\") }}}}{{% endmacro %}}"
_MONTHS = "['', 'Jan', 'Feb', 'März', 'April', 'Mai', 'Juni', 'Juli', 'Aug', 'Sept', 'Okt', 'Nov', 'Dez']"
_STATUS = "{'paid': '✅', 'open': '⏳', 'overdue': '⚠️', 'none': '📅'}"
_INTERVALS = str(INTERVAL_LABELS_DE)
_MODES = str({"auto": "🔄 Auto", "manual": "✋ Manuell", "variable": "🧾 Variabel"})


def _fixed_overview(entity_id: str) -> str:
    """Totals of both currencies side by side (full-width HTML table), plus the payees."""
    td = '<td align="right">'
    return (
        _FMT.format()
        + f"{{% set t = state_attr('{entity_id}', 'totals') or {{}} %}}"
        f"{{% set c = state_attr('{entity_id}', 'converted') or {{}} %}}"
        f"{{% set py = state_attr('{entity_id}', 'payees') or {{}} %}}"
        "{% set a, b, g = t.get('CHF') or {}, t.get('THB') or {}, c.get('CHF') or {} %}"
        "{% if a or b %}"
        '<table width="100%"><tr><th align="left"></th><th align="right">@CH CHF</th>'
        '<th align="right">@TH THB</th><th align="right">Gesamt in CHF</th></tr>'
        "<tr><td>🔁 Monatlich fix</td>@TD{{ f(a.monthly) }}</td>@TD{{ f(b.monthly) }}</td><td></td></tr>"
        "<tr><td>📆 Jahresposten (pro Jahr)</td>@TD{{ f(a.yearly) }}</td>@TD{{ f(b.yearly) }}</td><td></td></tr>"
        "<tr><td><b>Pro Monat</b> (Jahresposten umgelegt)</td>@TD<b>{{ f(a.per_month) }}</b></td>"
        "@TD<b>{{ f(b.per_month) }}</b></td>@TD<b>{{ f(g.per_month) }}</b></td></tr>"
        "<tr><td><b>Pro Jahr</b></td>@TD<b>{{ f(a.per_year) }}</b></td>@TD<b>{{ f(b.per_year) }}</b></td>"
        "@TD<b>{{ f(g.per_year) }}</b></td></tr>"
        "<tr><td>✅ Diesen Monat bezahlt</td>@TD{{ f(a.paid_month) }} / {{ f(a.planned_month) }}</td>"
        "@TD{{ f(b.paid_month) }} / {{ f(b.planned_month) }}</td><td></td></tr></table>"
        "{% if py %}\n\n**Empfänger** (pro Monat, Jahresposten umgelegt): "
        "{% for name, v in py.items() %}{{ name }} {% for cur, val in v.items() if val %}{{ f(val) }} {{ cur }}"
        "{% if not loop.last %} + {% endif %}{% endfor %}{% if not loop.last %} · {% endif %}{% endfor %}{% endif %}"
        "{% else %}Noch keine Fixkosten erfasst.{% endif %}"
    ).replace("@CH", _flag("CHF")).replace("@TH", _flag("THB")).replace("@TD", td)


def _fixed_next(entity_id: str, count: int = 6) -> str:
    """The next due fixed costs of both currencies."""
    return (
        _FMT.format()
        + f"{{% set items = (state_attr('{entity_id}', 'items') or []) | sort(attribute='next_due') | list %}}"
        "{% if items %}<table width=\"100%\">"
        f"{{% for i in items[:{count}] %}}{{% set d = i.next_due %}}"
        "<tr><td>{{ d[8:10] }}.{{ d[5:7] }}.{{ d[:4] }}</td><td>{{ i.name }}</td>"
        '<td align="right">{{ f(i.amount) }} {{ i.currency }}</td><td>{{ i.badge' + _NO_ESTIMATE + ' }}</td></tr>{% endfor %}</table>'
        "{% else %}Keine Fixkosten.{% endif %}"
    )


def _fixed_list(entity_id: str, currency: str) -> str:
    """All fixed costs of one currency in one full-width HTML table, next due first."""
    r = '<td align="right">'
    return (
        f"### {_flag(currency)} {currency}\n\n"
        + _FMT.format()
        + f"{{% set iv = {_INTERVALS} %}}{{% set st = {_STATUS} %}}{{% set md = {_MODES} %}}"
        f"{{% set items = (state_attr('{entity_id}', 'items') or []) | selectattr('currency', 'eq', '{currency}')"
        " | sort(attribute='next_due') | list %}"
        '{% if items %}<table width="100%"><tr><th align="left">Fällig</th><th align="left">Posten</th>'
        '<th align="left">Intervall</th><th align="right">Betrag</th><th align="right">Ø / Monat</th>'
        '<th align="left">An / von</th><th align="left">Art</th><th align="center">Status</th></tr>'
        "{% for i in items %}{% set d = i.next_due %}"
        "<tr><td>{{ d[8:10] }}.{{ d[5:7] }}.{{ d[:4] }}</td><td>{{ '📺 ' if i.abo }}{{ i.name }}</td>"
        "<td>{{ iv.get(i.interval, i.interval) }}</td>@R{{ '≈ ' if i.variable }}{{ f(i.amount) }}</td>@R{{ f(i.per_month) }}</td>"
        "<td>{{ ('→ ' ~ i.payee) if i.payee else ((i.paid_from or '–').split(' · ') | last) }}</td>"
        "<td>{{ md.get(i.mode, '') }}</td>"
        '<td align="center">{{ st[i.status] }}</td></tr>{% endfor %}'
        "<tr><td><b>Total</b></td><td></td><td></td><td></td>@R<b>{{ f(items | sum(attribute='per_month')) }}</b></td>"
        "<td></td><td></td><td></td></tr></table>"
        "\n\n" + _help("Symbole", [
            "✅ bezahlt · ⏳ offen · ⚠️ überfällig · 📅 noch nicht fällig · 📺 Abo",
            "🔄 automatisch · ✋ manuell · 🧾 Schätzung (≈ Ø der echten Zahlungen bzw. Schätzung)",
        ]) + "{% else %}Keine Fixkosten in " + currency + ".{% endif %}"
    ).replace("@R", r)


_BAR = (
    "{% macro bar(p) %}{% set n = [[((p or 0) / 10) | round(0, 'floor') | int, 0] | max, 10] | min %}"
    "{{ '▓' * n }}{{ '░' * (10 - n) }}{% endmacro %}"
)
def _flag(currency: str) -> str:
    """Small flag image (emoji flags show as letters on Windows)."""
    code = {"CHF": "ch", "THB": "th"}.get(currency)
    return f'<img src="{FLAGS_URL}/{code}.svg" height="16" alt="{currency}">' if code else ""


def _cur_heading(currency: str) -> dict[str, Any]:
    return {"type": "markdown", "text_only": True, "content": f"### {_flag(currency)} {currency}"}


def _month_block(entity_id: str, currency: str) -> str:
    """One currency: fixed costs paid vs. planned, variable spending, what is left."""
    body = (
        "{% set o = state_attr('@E', 'month_overview') or {} %}"
        "{% if o %}### @F @C\n\n| | | |\n|:--|--:|:--|\n"
        "| 📌 Fixkosten bezahlt | {{ f(o.fixed_paid) }} / {{ f(o.fixed_planned) }} | "
        "{% if o.fixed_planned %}{{ bar(o.fixed_percent) }} {{ '%.0f' % o.fixed_percent }}%{% else %}keine diesen Monat{% endif %} |\n"
        "| 🛒 Alltag ausgegeben | {{ f(o.variable) }}{% if o.budget %} / {{ f([o.everyday_budget, 0] | max) }}{% endif %} | "
        "{% if o.everyday_percent is not none %}{{ bar(o.everyday_percent) }} {{ '%.0f' % o.everyday_percent }}%{% endif %} |\n"
        "{% if o.budget %}"
        "| 🎯 Monatsbudget (Fixkosten + Alltag){% if o.budget_auto %} (Ø Fixkosten){% endif %} | {{ f(o.fixed_planned + o.variable) }} / {{ f(o.budget) }} | "
        "{{ bar(o.used_percent) }} {{ '%.0f' % o.used_percent }}% "
        "{% if o.used_percent >= 100 %}🔴{% elif o.used_percent >= 85 %}🟡{% else %}🟢{% endif %} |\n"
        "{% if o.free >= 0 %}| **💚 Frei diesen Monat** | **{{ f(o.free) }}** | "
        "{{ f(o.free_per_day) }} pro Tag, noch {{ o.days_left }} Tage |\n"
        "{% else %}| **🔴 Über Budget** | **{{ f(-o.free) }}** | |\n{% endif %}"
        "{% else %}| 🎯 Budget | – | kein Monatsbudget gesetzt (Tab Budget & Erfassung) |\n{% endif %}"
        "{% if o.categories %}\n| Alltag nach Kategorie | Ausgegeben | Budget | |\n|:--|--:|--:|:--|\n"
        "{% for c in o.categories %}| {{ c.label }} | {{ f(c.spent) }} | "
        "{{ f(c.budget) if c.budget else '–' }} | "
        "{% if c.budget %}{{ bar(c.percent) }} {{ '%.0f' % c.percent }}%"
        "{% if c.percent >= 100 %} 🔴{% endif %}{% endif %} |\n{% endfor %}{% endif %}"
        "{% if o.special_items %}\n| ⭐ Sonderausgaben (nicht im Budget) | **{{ f(o.special) }}** |\n|:--|--:|\n"
        "{% for s in o.special_items %}| {{ s.date[8:10] }}.{{ s.date[5:7] }}. {{ s.text }} | {{ f(s.amount) }} |\n{% endfor %}{% endif %}"
        "{% endif %}"
    )
    return body.replace("@E", entity_id).replace("@F", _flag(currency)).replace("@C", currency)


def _budget_markdown(ids: _Ids) -> str:
    parts = [
        _month_block(eid, cur)
        for cur in CURRENCIES
        if (eid := ids.cur("sensor", cur, "budget_used"))
    ]
    if not parts:
        return "Noch keine Konten."
    return _FMT.format() + _BAR + "\n\n".join(parts)
