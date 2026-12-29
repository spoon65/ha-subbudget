# 💸 SubBudget (CHF / THB) für Home Assistant

Custom Integration, die dich an Abos und wiederkehrende Zahlungen erinnert, in **Schweizer Franken und Thai Baht**, mit automatischer Umrechnung (EZB-Kurs).

## Features

- **Abos per UI** anlegen, bearbeiten und löschen (Config-Subentries, kein YAML).
- Pro Abo: Betrag, Währung (CHF/THB), Intervall (wöchentlich bis jährlich), Fälligkeit, Kategorie, Vorlauf für die Erinnerung, Notizen.
- **Automatisch abgebucht** (Lastschrift): Das Datum springt nach der Fälligkeit von selbst weiter. **Manuell**: Du drückst „Als bezahlt markieren“, bis dahin kommt täglich eine Erinnerung an die Überfälligkeit.
- **Erinnerungen** X Tage vorher und am Fälligkeitstag, als
  - Push an ein oder mehrere Ziele (mit Komma getrennt): **notify-Entitäten wie ntfy** (`notify.coco_info`) oder klassische `notify.*`-Aktionen (Companion-App). Einstellen unter Integration → Konfigurieren; im Tab **Fixkosten** gibt es „Testnachricht senden“ und pro Posten „Erinnerung (Tage vorher)“, 0 = aus. Funktioniert für Abos und Fixkosten gleich, ohne zusätzliche Entitäten pro Posten,
  - persistente HA-Benachrichtigung,
  - Event `subbudget_payment_due` für eigene Automationen.
- **Summen** für Monat und Jahr, jeweils in CHF *und* THB, aufgeschlüsselt nach Kategorie (Attribut `by_category`).
- **Wechselkurs** CHF→THB von frankfurter.dev (EZB, alle 6 h, kein API-Key) oder ein manueller Kurs.
- **Kalender** mit allen Zahlungsterminen.

## 📊 Budgetplaner mit zwei Konten (ab v1.2)

Jeder Eintrag ist eine **💸 Ausgabe** (Miete, Internet, Versicherung, Abo …) oder eine **💰 Einnahme** (Lohn, Nebeneinkommen …) und läuft über ein **Konto**: **CHF** (Schweiz) oder **THB** (Thailand).

Pro Konto gibt es ein eigenes Gerät, **Konto CHF** bzw. **Konto THB**, mit Werten in Originalwährung. Dazu kommt das Gerät **Gesamt** mit beiden Konten, umgerechnet in die Hauptwährung.

| Sensor | Bedeutung |
|---|---|
| Einnahmen / Ausgaben / Saldo Ø Monat | Durchschnitt (jährliche Posten auf Monate verteilt) |
| … diesen Monat / dieses Jahr | Tatsächliche Termine im Kalendermonat bzw. -jahr |
| Noch offen diesen Monat | Ausgaben bis Monatsende inkl. überfälliger |
| Sparquote | (Einnahmen − Ausgaben) / Einnahmen |
| Budget übrig / genutzt | Gegen das Monatsbudget des Kontos |

**Im Dashboard bedienbar:**
- `number.konto_chf_monthly_budget` / `number.konto_thb_monthly_budget`: Monatsbudget direkt eintippen.
- `todo.subbudget_open_payments`: **Offene Zahlungen** (fällig bis Monatsende oder in 7 Tagen, inkl. überfälliger). **Abhaken = bezahlt**, die Fälligkeit springt aufs nächste Intervall.

## 🏦 Banken, Konten & Kreditkarten (ab v2.1)

Auf der Integrationsseite gibt es neben „Abo hinzufügen“ jetzt auch:

- **Bank hinzufügen**: beliebig viele Banken (z. B. UBS, Kasikornbank).
- **Konto hinzufügen**: pro Bank beliebig viele Konten (Privatkonto, Sparkonto …), jedes mit **fester Währung** (CHF oder THB) und Startsaldo.
- **Kreditkarte hinzufügen**: fest an ein **Abrechnungskonto** gebunden. Buchungen auf der Karte belasten dieses Konto.
  - **Eigener Saldo (Monatsrechnung)** (ab v2.15.0): Kartenkäufe sammeln sich auf der Karte, das Konto bleibt unberührt bis zur Abbuchung. So stimmt der Kontostand jeden Tag mit dem E-Banking. `sensor.<karte>_open_balance` zeigt, was die nächste Rechnung sein sollte.
  - **Abrechnung zusammen mit**: für eine virtuelle oder Zusatzkarte auf derselben Rechnung. Ihre Käufe zählen zur offenen Summe der Hauptkarte.
  - **Kartenabrechnung** am Abbuchungstag: im Bank-Tab bei Konto / Karte die Karte wählen, Rechnungsbetrag eintippen. Die Karte zeigt *erfasst*, *Rechnung* und *Differenz*. **Buchen** bucht eine ↔️ Umbuchung Konto → Karte (zählt nicht doppelt ins Budget). Rechnung höher als erfasst: die Differenz wird als Ausgabe gebucht (nicht erfasste Käufe, Gebühren). Rechnung tiefer: der Rest (Käufe nach Rechnungsschluss) bleibt für die nächste Rechnung offen.

**Umbuchung zwischen eigenen Konten** (ab v2.16.0): im Bank-Tab (Karte „↔️ Umbuchung“) oder unter „Neu erfassen“ *Von Konto*, *Nach Konto*, Betrag und Datum wählen → **Buchen**. Geht innerhalb einer Bank (Privatkonto → Sparkonto) und zwischen Banken. Bei anderer Währung den gutgeschriebenen Betrag eintippen, sonst rechnet der Kurs. Umbuchungen erscheinen mit ↔️ und zählen nicht ins Budget.

Abos wählen unter **„Bezahlt von“** ein Konto oder eine Karte. Wird ein Abo bezahlt (Button, To-do-Liste, Lastschrift-Automatik oder `subbudget.mark_paid`), entsteht automatisch eine **Buchung** auf diesem Konto. Rückwirkende Fälligkeiten vor dem Anlegen werden nicht nachgebucht.

Buchungen liegen in `.storage/subbudget.<entry_id>` und überleben Neustarts.

| Entität | Was |
|---|---|
| `sensor.<bank>_<konto>_balance` | Kontostand in Kontowährung; Attribute: Einnahmen/Ausgaben und Buchungen des Monats, Gegenwert in der anderen Währung |
| `sensor.<karte>_spent_this_month` | Kartenumsatz im Kalendermonat; Attribute: Limite, verfügbar, Buchungen |
| `sensor.<karte>_open_balance` | Nur Karten mit eigenem Saldo: offen bis zur nächsten Abrechnung; Attribute: offene Buchungen, letzte Abrechnung, `preview` (erfasst vs. eingetippte Rechnung) |
| `sensor.<bank>_total_balance` | Alle Konten der Bank, umgerechnet in die Hauptwährung |
| `sensor.subbudget_total_balance_all_accounts` | Alle Konten, umgerechnet; Attribute `chf`, `thb`, `total_chf`, `total_thb` |
| `sensor.subbudget_bookings_this_month` | Anzahl Buchungen im Monat; Attribut `transactions` |

### 💱 Wechselkurs über Wise

Unter **Einstellungen** wählst du den **Wechselkurs-Sensor** (Default `sensor.chf_thb_kurs`, Wert = THB pro 1 CHF). Er wird für alle Umrechnungen genutzt. Reihenfolge: manueller Kurs → Sensor → EZB-Kurs (frankfurter.dev) → letzter bekannter Kurs.

### 🛠️ Aktionen

| Aktion | Zweck |
|---|---|
| `subbudget.add_transaction` | Ausgabe/Einnahme auf Konto oder Karte buchen. Andere Währung als das Konto? Wird mit dem Kurs umgerechnet (z. B. THB-Einkauf mit CHF-Karte). |
| `subbudget.delete_transaction` | Buchung löschen (bei Überweisungen beide Seiten) |
| `subbudget.add_transfer` | Überweisung zwischen zwei Konten, z. B. CHF → THB; erhaltener Betrag optional |
| `subbudget.set_balance` | Kontostand auf einen Wert setzen (bucht eine Korrektur) |
| `subbudget.settle_card` | Kartenabrechnung buchen (Karte mit eigenem Saldo): `card`, `amount` = Rechnungsbetrag, optional `date`, `book_difference` (Standard: ja) |
| `subbudget.add_subscription` | Abo anlegen (wie im UI) |
| `subbudget.mark_paid` | Abo als bezahlt markieren |
| `subbudget.get_transactions` | Buchungen eines Zeitraums abrufen (Antwort-Aktion) |

Konten und Karten gibst du als Name (`Visa`), als `Bank / Konto` (`UBS / Privatkonto`) oder als ID an.

```yaml
action: subbudget.add_transaction
data:
  source: Visa
  amount: 350
  currency: THB
  category: food
  description: 7-Eleven
```

## 🎯 Monatsbudgets (ab v2.2)

Budgets gibt es pro Währung **gesamt** und **pro Kategorie**:

- Gesamtbudget direkt im Dashboard: `number.chf_monthly_budget` / `number.thb_monthly_budget`.
- Kategorien per Aktion `subbudget.set_budget` (`currency`, `amount`, optional `category`; `0` entfernt das Budget).

**Aktuell** = gebuchte Ausgaben im Kalendermonat (Überweisungen und Saldo-Korrekturen zählen nicht). **Prognose** = Aktuell plus Abos, die bis Monatsende noch fällig sind.

| Sensor | Bedeutung |
|---|---|
| `sensor.chf_budget_used` / `sensor.thb_budget_used` | % des Budgets verbraucht; Attribute `budget`, `spent`, `forecast`, `remaining` und `categories` (je Kategorie dasselbe) |
| `sensor.chf_budget_remaining` | Budget minus gebuchte Ausgaben |
| `sensor.chf_booked_spending_this_month` | Gebuchte Ausgaben im Monat |
| `sensor.gesamt_budget_used` / `…_budget_remaining` | Beide Währungen, umgerechnet in die Hauptwährung (Wise-Kurs) |

> Ab v2.2 heissen die Währungs-Geräte **CHF** / **THB** statt „Konto CHF/THB“, weil es jetzt echte Konten gibt. Bestehende Entity-IDs bleiben, neu angelegte heissen `sensor.chf_…`.

## 📆 Fixkosten-Plan (ab v2.4)

Fixkosten sind einfach Abos/Daueraufträge, egal ob monatlich (z. B. Haushaltsgeld) oder jährlich (z. B. Krankenkasse im Oktober). Neu gibt es dafür:

- das optionale Feld **Empfänger** (z. B. „Fern“), damit Überweisungen an eine Person gruppiert werden;
- den Sensor `sensor.subbudget_fixed_costs_per_month`. Sein Wert sind die Fixkosten pro Monat, Jahresposten auf den Monat umgelegt und in die Hauptwährung umgerechnet. Die Attribute enthalten alle Posten (mit Fälligkeitsmonaten und Status bezahlt/offen/überfällig), die Summen pro Währung (monatlich, jährlich, geplant vs. bezahlt in diesem Monat und Jahr), die Summen pro Empfänger und das umgerechnete Total;
- den Dashboard-Tab **Fixkosten**, getrennt nach CHF und THB, je mit „Jährlich“, „Monatlich“ und Summen, plus das umgerechnete Total. Abos der Kategorien Streaming und Software erscheinen dort als **eine** Zeile „Abos“ pro Währung (Ø pro Monat), einzeln bleiben sie für Fälligkeiten und Abhaken erhalten.

```yaml
action: subbudget.add_subscription
data:
  name: Haushalt
  amount: 70000
  source: Kasikorn / Sparkonto
  start_date: "2026-12-25"
  payee: Fern
```

## 📊 Monat im Griff (ab v2.6)

Die Karte auf der Übersicht zeigt pro Währung, was diesen Monat Sache ist:

- **Fixkosten bezahlt**: bezahlt von geplant (alle wiederkehrenden Ausgaben, die diesen Monat fällig sind)
- **Alltag ausgegeben**: alle anderen Buchungen (ohne Überweisungen, Saldo-Korrekturen und ⭐ Sonderausgaben), verglichen mit dem, was das Budget nach den Fixkosten übrig lässt
- **Monatsbudget (Fixkosten + Alltag)** und **Frei diesen Monat**: Monatsbudget minus Fixkosten minus Alltag, dazu der Betrag pro verbleibendem Tag
- Kategorien auf Deutsch, mit Balken gegen das Kategorie-Budget (nur variable Ausgaben)

Die Zahlen stehen als Attribut `month_overview` am Sensor „Budget genutzt“ der Währung.

## 📺 Abos sehen (ab v2.7)

- Abos sind ganz normale Fixkosten-Posten im Budget ihrer Währung (ab v2.14.4, keine separate Abo-Tabelle und kein „Abo?“-Feld mehr). Posten der Kategorie Streaming/Software bekommen automatisch ein 📺.
- **Nächste Zahlungen** auf der Übersicht findet neue Abos automatisch, ohne das Dashboard neu zu erzeugen.
- Nach „Speichern“ im Formular zeigt eine Zeile darunter, was gespeichert wurde. Das Formular leert sich danach.

### Als bezahlt markieren ohne Buchung (ab v2.8)

**Zahlung bestätigen** (Übersicht): offene Zahlung wählen, Betrag, Konto und Datum prüfen → **Buchen**. Ab v2.17.0 ist das Konto wählbar: vorausgewählt ist das hinterlegte, ein anderes gilt nur für diese eine Zahlung. Hat es eine andere Währung, rechnet der Kurs um. Als Aktion: `subbudget.mark_paid` mit `source: "UBS / Privatkonto"`.

`subbudget.mark_paid` mit `book: false` setzt nur die Fälligkeit weiter, ohne Buchung. Praktisch, wenn der Kontostand die Zahlung schon enthält.

## ⭐ Sonderausgaben getrennt vom Monatsbudget (ab v2.18)

Autokauf, Renovation, neue Waschmaschine: Einmalige Ausgaben sollen das Monatsbudget nicht rot färben. Mit dem Schalter **⭐ Sonderausgabe** (unter „Neu erfassen“) sinkt der Kontostand wie immer, die Buchung zählt aber nicht in Budget-Prozent, Ampel und Kategorie-Budgets.

- **Nachträglich:** „Buchung ändern / löschen“ → Buchung wählen → Schalter umlegen → Speichern. Als Aktion: `subbudget.mark_special` mit `transaction_id` (und `special: false` zum Zurücknehmen), beim Erfassen `subbudget.add_transaction` mit `special: true`.
- **„Monat im Griff“** zeigt getrennt: 📌 Fixkosten (bezahlt / geplant), 🛒 Alltag (ausgegeben / was das Budget nach den Fixkosten übrig lässt), 🎯 Monatsbudget (Fixkosten + Alltag) und darunter die ⭐ Sonderausgaben mit Summe.
- Zahlungen von automatischen oder manuellen Fixkosten können keine Sonderausgabe sein.
- **Keine Doppelzählung mehr:** Eine Fixkosten-Zahlung, die von Hand gebucht wurde (gleicher Name oder Empfänger, gleicher Betrag, gleicher Monat), zählt in „Monat im Griff“ nur noch als Fixkosten und nicht zusätzlich als Alltag.

## 🔄 Ausführungsart: automatisch, manuell, variabel (ab v2.12)

Jeder wiederkehrende Posten hat eine **Ausführung**:

| Ausführung | Beispiele | Am Fälligkeitstag | Erinnerung (Standard) | In „Zu erledigen“ |
|---|---|---|---|---|
| 🔄 **Automatisch** | Dauerauftrag (AHV), Lastschrift, Abo per Karte (Spotify · Visa), fixer Lohn | wird **selbst verbucht**, Datum springt weiter | **aus** (einschaltbar: dann ein Hinweis vorab, kein Nachhaken) | nein |
| ✋ **Manuell** | Miete per E-Banking, Haushaltsgeld | wartet aufs Abhaken, Abhaken bucht den festen Betrag | am Fälligkeitstag (oder X Tage vorher), dann täglich bis abgehakt | ja |
| 🧾 **Variabel / Schätzung** | Strom, Wasser, Food, Haushaltsgeld, alles mit geschätztem Budget-Betrag | wartet aufs Abhaken, **Abhaken bucht nichts** | am Fälligkeitstag, dann täglich bis abgehakt | ja, mit „Schätzung ≈ …“ |

- **Variable Rechnungen:** Du erfasst die echte Zahlung als normale Buchung. Enthält der Text den Namen oder den Empfänger des Postens (z. B. „Strom Nov“ oder „EKZ Rechnung“), wird sie dem Posten zugeordnet. Danach rechnet SubBudget mit dem **Ø der letzten 3 Perioden** (z. B. Monate) statt mit der Schätzung. Pro Periode werden alle zugeordneten Buchungen addiert, ein Food-Budget mit vielen Einkäufen zählt also als Monatssumme. Die laufende Periode zählt erst, wenn sie vorbei ist (Food wird am 1. abgehakt und den ganzen Monat gefüllt); bis dahin plant SubBudget mindestens mit der Schätzung. Passen mehrere Posten zum Text, gewinnt der genaueste („Auto Versicherung“ vor „Auto“); gewinnt ein automatischer Posten, wird nichts zugeordnet. Das gilt, also auch bei „Ø / Monat“, „noch offen“ und im Budget. Alternativ: `subbudget.mark_paid` mit `amount: 95.50` bucht genau diesen Betrag.
- **Abo-Haken:** Pro Posten einstellbar, ob er zur Abo-Gruppe gehört (z. B. auch Fitness oder Zeitung). Ohne Angabe gilt: Streaming und Software sind Abos.
- **Nächste Zahlungen** zeigt zu jedem Posten ein Badge, z. B. `🔄 Auto-Abbuchung · 💳 Visa`, `✋ Manuell · Privatkonto` oder `🧾 Schätzung · Sparkonto` (`🧾 Ø echte Zahlungen`, sobald echte Zahlungen da sind).
- **Bestehende Posten** werden automatisch übernommen: „Automatisch abgebucht“ an → Automatisch, aus → Manuell. Eine bisher gespeicherte Erinnerungs-Einstellung bleibt erhalten. Wer die Abo-Hinweise loswerden will, setzt im Tab Fixkosten unter Bearbeiten „Erinnerung“ auf 0.
- Automatische Posten werden jetzt **am Fälligkeitstag selbst** verbucht (bisher am Tag danach).
- **Erinnerung** (ab v2.12.3): Auswahl *Aus / Am Fälligkeitstag / 1–14 Tage vorher*. Standard: manuell und variabel am Fälligkeitstag, automatisch aus. Automatisch mit „Am Fälligkeitstag“ meldet einmal „heute abgebucht“.
- **„Buchung ändern / löschen“ oben rechts** (ab v2.14.6): im Tab „Budget & Erfassung“ steht die Karte jetzt in der dritten Spalte oben, ohne Scrollen sichtbar. Die Buchungsliste folgt darunter über zwei Spalten. In „Nächste Zahlungen“ und „Als Nächstes fällig“ stehen keine „Schätzung“ und kein „≈“ mehr: variable Posten erscheinen wie manuelle (✋), der echte Betrag wird als Buchung erfasst. Die Budget-Karte heisst jetzt „Monatsbudgets (Obergrenzen)“ und sagt, dass Budgets keine Zahlungen sind. Ohne angelegtes Konto zeigt „Konto / Karte“ „–“ statt „unknown“.
- **Übersicht in drei festen Spalten** (ab v2.14.5): links Kontostände und „Zu erledigen“, Mitte „Nächste Zahlungen“, rechts Budget-Anzeigen und „Monat im Griff“. Im Tab „Budget & Erfassung“ steht „Monat im Griff“ nicht mehr doppelt.
- **Abo-Feld entfernt** (ab v2.14.4): Das Feld „Abo?“ ist aus den Formularen raus, das 📺 kommt allein aus der Kategorie. Die Sensor-Attribute `abos`, `chf_abos` und `thb_abos` gibt es nicht mehr. In `chf_monthly` / `thb_monthly` stehen Abos einzeln statt als Sammelzeile.
- **Hilfetexte eingeklappt** (ab v2.14.1): Erklärungen im Dashboard stehen als einzeilige „ℹ️ …“-Zeile da und klappen erst beim Antippen auf.
- **Monatsbudget automatisch** (ab v2.14): Ohne eingetippten Wert ist das Gesamtbudget pro Währung die Summe aller Fixkosten pro Monat (jährliche Posten durch 12). Ein eingetippter Wert gilt fest, 0 schaltet zurück auf automatisch. Attribut `automatic` am Budget-Feld zeigt den Modus.
- **Schätzungen** (ab v2.13): Variable Posten rechnen pro Periode (Summe aller Buchungen) statt pro Einzelzahlung, und die Monatsübersicht zählt nichts doppelt: geplant ist der höhere Wert aus Schätzung und bisher Bezahltem.
- **Letzte Beschreibungen** (ab v2.12.1): Im Formular „Neu erfassen“ eine frühere Beschreibung wählen. Text, Kategorie, Art und Konto werden übernommen, damit dieselbe Firma immer gleich heißt (nicht einmal „Wasser“ und dann „Wasser PWA“).

## ✏️ Bearbeiten und Löschen im Dashboard (ab v2.9)

Jeder Tab hat eine Aufgabe:

- **Budget & Erfassung:** oben nur Neues erfassen (Buchung oder Abo). Buchungen ändern oder löschen: Karte **Buchung ändern / löschen** oben rechts (zeigt die Buchungen des gewählten Monats).
- **Fixkosten:** Karte **Posten bearbeiten**. Abo oder Fixkosten-Posten wählen, Felder ändern, **Änderung speichern** oder **Löschen** (mit Rückfrage). Das Datum ist die nächste Fälligkeit; ein anderes Datum startet den Zahlungsplan ab dort neu.

Überweisungen lassen sich nur löschen (beide Teile) und neu erfassen.

## 💾 Sichern und Exportieren (ab v2.6)

- **Sichern**: Alle Daten liegen in `/config/.storage/` und sind in jedem Home-Assistant-Backup enthalten.
- **Exportieren**: Knopf „Export erstellen“ (Tab Budget & Erfassung) oder Dienst `subbudget.export`.
  Er schreibt `buchungen.csv`, `fixkosten.csv`, `konten.csv` (Excel, Trennzeichen `;`) und `daten.json`
  nach `/config/subbudget_exports/` und zeigt die Download-Links als Benachrichtigung.
- Der Ordner ist **nicht öffentlich** (nicht unter `/local`). Die Links sind signiert und eine Stunde gültig;
  danach einfach neu exportieren. Jeder Export ersetzt den vorherigen.
- Ab v2.6.2 werden alte Exporte aus `/config/www/subbudget/` (v2.6.0/2.6.1) beim Start automatisch gelöscht.

## 📱 Dashboard (ab v2.3)

SubBudget bringt Formular-Entitäten mit, damit du im Dashboard erfassen kannst, ohne Helfer anzulegen:

- **Neue Buchung**: Konto/Karte, Typ, Betrag, Währung (Kontowährung oder umrechnen), Kategorie, Beschreibung, Datum → **Buchung speichern**.
- **Als Abo speichern**: dieselben Felder plus Intervall; Beschreibung = Name, Datum = erste Fälligkeit.
- **Budget**: Währung, Kategorie (oder Gesamt), Betrag → **Budget speichern**.
- **Buchungsliste Monat**: standardmässig der aktuelle Monat; ältere Monate per Auswahl.

Das passende Dashboard erzeugst du mit der Aktion **`subbudget.get_dashboard`** (Entwicklerwerkzeuge → Aktionen → „Antwort anzeigen“). Die Antwort ist die komplette Lovelace-Konfiguration mit den Tabs **Übersicht**, **Budget & Erfassung** und **einem Tab pro Bank**. Neues Dashboard anlegen → ⋮ → **Rohkonfigurations-Editor** → Antwort einfügen. Nach neuen Banken oder Konten einfach erneut erzeugen. Es werden nur eingebaute Karten verwendet.

### ✨ Schönere Darstellung (optional, ab v2.5)

`subbudget.get_dashboard` mit `style: enhanced` erzeugt Tabellen mit **flex-table-card** (sortierbar, Summenzeile) und Kontostände mit **Mushroom**-Karten. Beide vorher per HACS installieren. Ohne `style` (oder `basic`) kommen nur Standard-Karten zum Einsatz.

```yaml
action: subbudget.get_dashboard
data:
  style: enhanced
```

## Installation

1. Ordner `custom_components/subbudget` nach `/config/custom_components/` kopieren (oder dieses Repo in HACS als Custom Repository hinzufügen).
2. Home Assistant neu starten.
3. **Einstellungen → Geräte & Dienste → Integration hinzufügen → „SubBudget“**.
4. Auf der Integrationsseite **„Abo hinzufügen“** klicken, und zwar für jedes Abo einmal.

Voraussetzung: Home Assistant 2025.6 oder neuer.

### Umstieg von „Abo-Finanzcheck“ (≤ 1.2.0)

Ab Version 2.0.0 heisst die Integration **SubBudget** (Domain `subbudget`), weil es „Abo-Finanzcheck“ als Name schon gibt. Home Assistant sieht das als neue Integration, eine automatische Übernahme gibt es nicht:

1. Einträge notieren (oder Screenshot), dann die alte Integration „Abo-Finanzcheck“ unter **Geräte & Dienste** löschen.
2. Ordner `/config/custom_components/abo_finanzcheck` entfernen, `custom_components/subbudget` hineinkopieren, HA neu starten.
3. SubBudget neu einrichten und die Einträge wieder anlegen.
4. In Dashboards und Automationen `abo_finanzcheck` durch `subbudget` ersetzen (Entity-IDs wie `sensor.subbudget_…`, Event `subbudget_payment_due`).

## Entitäten

| Entität | Was |
|---|---|
| `sensor.<abo>_nachste_zahlung` | Datum der nächsten Zahlung; Attribute: `amount_chf`, `amount_thb`, `days_until` … |
| `sensor.<abo>_tage_bis_zahlung` | Tage bis fällig (negativ = überfällig) |
| `sensor.<abo>_betrag` | Betrag in Originalwährung; Attribute `monthly_chf`/`monthly_thb` |
| `button.<abo>_als_bezahlt_markieren` | Schiebt die Fälligkeit ein Intervall weiter |
| `sensor.subbudget_monatliche_kosten_chf` / `_thb` | Monatssumme |
| `sensor.subbudget_jahrliche_kosten_chf` / `_thb` | Jahressumme |
| `sensor.subbudget_wechselkurs_chf_thb` | THB pro CHF |
| `sensor.subbudget_nachste_fallige_zahlung` | Nächste Zahlung über alle Abos |
| `sensor.subbudget_fallig_in_7_tagen` | Anzahl; Attribut `payments` + `total_chf`/`total_thb` |
| `button.subbudget_erinnerungen_jetzt_prufen` | Erinnerungen sofort auslösen (zum Testen) |
| `calendar.subbudget_abo_zahlungen` | Kalender |

> Die genauen Entity-IDs hängen von der Sprache deiner HA-Instanz ab. Prüfe sie unter *Einstellungen → Entitäten*.

## Dashboard-Beispiel

```yaml
type: vertical-stack
cards:
  - type: glance
    title: 💸 Abos
    entities:
      - entity: sensor.subbudget_monatliche_kosten_chf
        name: Monat CHF
      - entity: sensor.subbudget_monatliche_kosten_thb
        name: Monat THB
      - entity: sensor.subbudget_fallig_in_7_tagen
        name: Bald fällig
      - entity: sensor.subbudget_wechselkurs_chf_thb
        name: Kurs
  - type: calendar
    entities:
      - calendar.subbudget_abo_zahlungen
    initial_view: listWeek
```

## Automation-Beispiel (eigene Benachrichtigung)

```yaml
alias: Abo-Erinnerung an Telegram
mode: queued
triggers:
  - trigger: event
    event_type: subbudget_payment_due
actions:
  - action: notify.telegram
    data:
      message: "{{ trigger.event.data.message }}"
```

Event-Daten: `name`, `amount`, `currency`, `amount_chf`, `amount_thb`, `due_date`, `days_until`, `category`, `interval`, `message`.

## Tests

```bash
pip install pytest-homeassistant-custom-component
pytest
```
