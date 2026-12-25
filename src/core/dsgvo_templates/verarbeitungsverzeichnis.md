# Verzeichnis von Verarbeitungstätigkeiten (Art. 30 DSGVO)

**Verantwortlicher:** {{ facility_name }}
**Datenschutzbeauftragte/r:** [Name und Kontakt eintragen]
**Erstellt:** {{ date }}
**Version:** 1.6 (Softwarestand v0.99.16, 2026-12-25)

---

## 1. Dokumentation sozialer Kontakte

### 1.1 Zweck der Verarbeitung
- Dokumentation von Kontakten mit begleiteten Personen
- Nachverfolgung von Beratungsgesprächen und Leistungen
- Statistische Auswertung für Fördergeber (öffentliche Fördermittelgeber/Behörden)
- Qualitätssicherung der sozialen Arbeit
{% time_budget active %}
- Zeitbudget (Modul eingeschaltet): Auswertung dokumentierter Kontaktzeiten
  für die Fallarbeit; der Bericht „Zeitauswertung“ fasst sie nach Kontaktart
  und Fallbezug zusammen, sofern ein aktiver Dokumentationstyp für Kontakte
  ein Dauerfeld führt und nicht von Berichten ausgenommen ist
{% end time_budget %}

### 1.2 Kategorien betroffener Personen
- Begleitete Personen der Einrichtung; Zielgruppe: [Zielgruppe eintragen, z. B. Jugendliche und junge Erwachsene, Ratsuchende einer Beratungsstelle, Bewohnerinnen eines Frauenhauses, Gäste einer Veranstaltung]
- Mitarbeitende der Einrichtung

### 1.3 Kategorien personenbezogener Daten
| Kategorie | Daten | Verschlüsselt |
|-----------|-------|---------------|
| Pseudonym | Selbstgewählter Name | Nein |
| Altersgruppe | Unter 18, 18–26, 27+, Unbekannt | Nein |
| Kontaktstufe | Nur Pseudonym, Mit Zusatzangaben | Nein |
| Kontaktdaten | Dokumentation einzelner Kontakte, Kontaktdauer gemäß Feldkonfiguration, Zielbezug (Zuordnung zu Wirkungszielen und Meilensteinen; neue Zuordnungen nur mit dem Modul „Wirkungsziele“, bereits gespeicherte bleiben beim Ausschalten dieses Moduls erhalten) | Teilweise |
{% time_budget active %}
| Zeitbudget | Fallbudget und Kennzeichnung als abrechenbar; Budgets von Wirkungszielen und Meilensteinen nur mit dem Modul „Wirkungsziele“; bereits gespeicherte bleiben beim Ausschalten dieses Moduls erhalten | Nein |
{% end time_budget %}
{% time_budget retained %}
| Zeitbudget (Bestandsdaten) | {{ time_budget_records }}, gespeichert aus einer früheren Nutzung; das Modul „Zeitbudget“ ist ausgeschaltet oder ruht, weil das Modul „Fälle“ oder „Personen“ ausgeschaltet ist; neue Angaben speichert der Server nicht | Nein |
{% end time_budget %}
| Sensible Felder | Felder, die die Einrichtung als verschlüsselt konfiguriert (z. B. Krisen- oder Gesundheitsnotizen) | Ja (Fernet) |
| Sperrvermerk (Art. 18) | Kennzeichen, Rechtsgrund (Art. 18 Abs. 1 lit. a–d), Zeitpunkt, setzende Person | Nein |

### 1.4 Rechtsgrundlage
- Art. 6 Abs. 1 lit. e DSGVO (öffentliches Interesse)
- Art. 9 Abs. 2 lit. g DSGVO (erhebliches öffentliches Interesse)
- Einrichtungsspezifische Grundlage: einschlägiges Fach- und Sozialrecht der Einrichtung (konkrete Rechtsgrundlage vor Freigabe ergänzen)

### 1.5 Empfänger
- Mitarbeitende der Einrichtung (je nach Rolle)
- Öffentliche Fördermittelgeber/Behörden (anonymisierte Statistik)
- IT-Dienstleister (Auftragsverarbeitung, siehe AVV)

### 1.6 Übermittlung in Drittländer
Eine Übermittlung in Drittländer erfolgt nur, wenn die Einrichtung sie selbst
konfiguriert, z. B. durch einen Dienst außerhalb der EU bzw. des EWR für die
optionale Fehlerüberwachung, den E-Mail-Versand oder die Off-Site-Sicherung.
Eingesetzte Dienste: [keine / Dienst, Land und geeignete Garantie eintragen];
siehe AVV § 6.

### 1.7 Löschfristen
| Kontaktstufe | Frist | Beginn der Frist |
|--------------|-------|------------------|
| Anonym | {{ retention_anonymous_days }} Tage | ab dem jeweiligen Kontakt (Ereignis) |
| Nur Pseudonym | {{ retention_identified_days }} Tage | ab dem jeweiligen Kontakt (Ereignis) |
| Mit Zusatzangaben | {{ retention_qualified_days }} Tage | ab Fallabschluss; ohne Fall ab Ereignisdatum; offener Fall ab letzter fachlicher Fallaktivität (Fallback Anlage) |

Die Fristen gelten je Ereignis. „Höchstfrist (verkürzt nur)“ am
Dokumentationstyp ergänzt den Stichtag; eine längere Frist verlängert nichts.
Der Standardlauf erzeugt für „Mit Zusatzangaben“ Vorschläge und löscht im Regelfall erst nach
manuelle Freigabe durch zwei verschiedene berechtigte Personen mit „Löschbestätigung“.

Den Vorschlag legt der Lauf an. Die manuelle Freigabe braucht zwei verschiedene aktive Personen der eigenen Einrichtung, jeweils mit Rolle Leitung oder Anwendungsbetreuung und dem Recht „Löschbestätigung“. Die erste Freigabe lässt den Vorschlag ausstehend (PENDING, „1 von 2 Freigaben“); erst die zweite andere Person gibt ihn endgültig frei (APPROVED). Mit nur einem berechtigten Konto bleibt es bei „1 von 2“; die erste Freigabe allein erlaubt keine Löschung. Zurückstellen, Legal Hold (auch aus der Personen-, Fall- oder Ereignisakte) und Ablehnung verwerfen die erste Freigabe mit Audit; bei einem erneuten manuellen Freigabeweg sind wieder zwei Freigaben nötig. Die Einrichtung benennt mindestens zwei berechtigte Konten. Die Compliance-Karte „Genehmiger für den Aufbewahrungslauf“ prüft Rolle und Anzahl (0 = kritisch, 1 = Warnung, mindestens 2 = ok). Die Karte „Genehmiger für Löschanträge“ zählt weiterhin aktive Löschantragsberechtigte unabhängig von ihrer Rolle. Ausnahme: Die Einrichtung kann die Auto-Freigabe nach mehrfacher Zurückstellung ausdrücklich einschalten (Opt-in, standardmäßig aus); nach der konfigurierten maximalen Zahl von Zurückstellungen und Ablauf der Wiedervorlage genehmigt der Lauf ohne zweite Person. Es zählen nur Zurückstellungen durch Personen mit dem Recht „Löschbestätigung“, wenn kein Aufschub desselben Vorschlags mehr läuft. Die Schwelle beträgt mindestens 1. Zurückstellen bleibt für Leitung und Anwendungsbetreuung auch ohne dieses Recht möglich. Hold und Art. 18 schützen auch diesen Weg. Zurückstellen schützt
bis zum Datum; Ablehnen erlaubt frühestens nach {{ retention_rejected_retry_days }}
Tagen eine neue Vorlage. Ohne Ereignis anonymisiert der Lauf nur Personen „Nur Pseudonym“
ohne offene Fälle nach {{ retention_identified_days }} Tagen ab dem jüngsten Zeitpunkt aus
Personenänderung, fachlicher Fallaktivität, Aufgabenänderung und Anhangsänderung an Person
oder Fall (Anlage, Ersetzung oder Entfernung). Personen „Mit Zusatzangaben“ ohne Ereignis
sind von der automatischen Anonymisierung ausgenommen; der Vorschlagsweg unterstützt
bisher nur Ereignisse, eine automatische Fristvollstreckung für diese Personen fehlt.
Hold und Art. 18
schützen im Lauf Ereignisse, Person und Historieninhalte. Die Soll-Matrix und
weitere Fristen (Aktivitäten, Papierkorb, Audit-Log, Ereignis-Historie und
Übergabenotizen) stehen im Löschkonzept.

Abweichend davon kann die Einrichtung die Auto-Freigabe ausdrücklich aktivieren (Opt-in, standardmäßig aus): Nach der konfigurierten maximalen Zahl von Zurückstellungen und Ablauf der Wiedervorlage genehmigt der Lauf den Vorschlag ohne zweite Person. Es zählen nur Zurückstellungen durch Personen mit dem Recht „Löschbestätigung“, wenn kein Aufschub desselben Vorschlags mehr läuft. Die Schwelle beträgt mindestens 1. Zurückstellen bleibt für Leitung und Anwendungsbetreuung auch ohne dieses Recht möglich. Hold und Art. 18 schützen auch diesen Weg.

### 1.8 Technische und organisatorische Maßnahmen
Siehe separates TOM-Dokument.

### 1.9 Einschränkung der Verarbeitung (Art. 18 DSGVO)
Bestreitet eine betroffene Person die Richtigkeit ihrer Daten (Art. 18 Abs. 1 lit. a) oder liegt einer der übrigen Tatbestände des Art. 18 Abs. 1 vor, kann an der Person ein **Sperrvermerk** gesetzt werden. Wirkung in der Software:

- Die Daten bleiben **gespeichert** (Art. 18 Abs. 2) — der Vermerk ist kein Löschsperrvermerk.
- Inhaltliche Verarbeitung ist gesperrt: Die Person kann nicht mehr bearbeitet und keinem neuen Kontakt, Fall oder Aufgabe zugeordnet werden.
- **Ausgenommen** ist der Berichtigungsworkflow (Art. 16) — er ist der Weg, auf dem die bestrittene Richtigkeit geprüft wird.
- Gespeichert wird nur der Rechtsgrund als Werteliste, nicht der strittige Sachverhalt; dieser liegt verschlüsselt am Berichtigungsantrag.
- Setzen und Aufheben werden protokolliert. Das Aufheben verlangt eine zweite berechtigte Person oder die Leitung; die Unterrichtungspflicht nach Art. 18 Abs. 3 (Hinweis an die betroffene Person vor dem Aufheben) ist **organisatorisch** zu erfüllen — die Software erzwingt sie nicht.

**Abgrenzung:** Der Sperrvermerk ist **nicht** der Legal Hold. Der Legal Hold blockiert die *Löschung* (Art. 17 Abs. 3), der Sperrvermerk die *Nutzung*. Beide können unabhängig voneinander bestehen.

---

## 2. Mitarbeiterverwaltung

### 2.1 Zweck der Verarbeitung
- Benutzerkonten für Systemzugang
- Nachvollziehbarkeit von Änderungen (Audit-Log)

### 2.2 Kategorien personenbezogener Daten
- Benutzername, Anzeigename, E-Mail-Adresse
- Rolle (Systemadministration, Anwendungsbetreuung, Leitung, Fachkraft, Assistenz), Berechtigung zur Bestätigung von Löschanträgen, Einrichtungszuordnung
- Telefonnummer, Sprache und interne Kontonotiz, sofern diese Felder genutzt werden
- Private Arbeitsnotiz im eigenen Profil, verschlüsselt gespeichert und in der Anwendung nur für das eigene Konto sichtbar
- Anzeigeeinstellung „Hausverbot-Details im Zeitstrom ausgeblendet“ als Prüfwert der ausgeblendeten Liste, ohne Namen und Gründe; gelöscht beim Wiedereinblenden oder bei der nächsten Anzeige einer geänderten Liste, nicht nach einer festen Frist
- Passwort-Hash, MFA-Pflicht und -Geräte, verschlüsselte TOTP-Secrets, gehashte Wiederherstellungscodes und Sicherheitsfristen
- Anmelde-, Sperr- und Audit-Daten wie Zeitpunkt, Aktion, Konto- und Einrichtungskennung sowie bei protokollierten Vorgängen die IP-Adresse
- Erfassende Person je Kontakt; zusammen mit der Kontaktdauer (Abschnitt 1.3) sehen berechtigte Rollen in der Ereignisliste, wer Kontakte welcher Dauer erfasst hat, und können nach der erfassenden Person filtern. Eine Leistungs- oder Verhaltenskontrolle ist organisatorisch untersagt; die Anwendung verhindert sie technisch nicht

### 2.3 Rechtsgrundlage
- Art. 6 Abs. 1 lit. b DSGVO (Arbeitsvertrag)

### 2.4 Löschfristen
- Bei Ausscheiden: Deaktivierung, Löschung nach 3 Jahren
- Private Arbeitsnotizen löscht der Aufbewahrungslauf {{ retention_personal_notes_days }} Tage nach der letzten Änderung. Wer den Text leert und speichert, löscht die Notiz sofort. Auch das Löschen des Kontos oder der Einrichtung entfernt sie.

---

## 3. Audit-Log

### 3.1 Zweck der Verarbeitung
- Nachvollziehbarkeit von Datenzugriffen (DSGVO-Compliance)
- Sicherheitsüberwachung

### 3.2 Kategorien personenbezogener Daten
- Benutzername, IP-Adresse, Zeitstempel
- Art der Aktion (Anmeldung, Export, Löschung etc.)

### 3.3 Rechtsgrundlage
- Art. 6 Abs. 1 lit. c DSGVO i. V. m. Art. 32 und Art. 5 Abs. 2 DSGVO sowie Art. 6 Abs. 1 lit. f DSGVO

### 3.4 Löschfristen
- Aufbewahrung: {{ auditlog_retention_months }} Monate rollierend, danach automatische Löschung (`0` schaltet die Löschung **ab**)
- Ebenfalls dauerhaft: der Nachweis je Charge der Historien-Redaktion (er belegt, dass die Unveränderlichkeit für bestimmte Zeilen legitim geöffnet wurde, und enthält Anzahl, Fristgrenze und Chargengrenzen — keine Inhalte)
- Ebenfalls dauerhaft: die Anerkennung eines Audit-Kettenbruchs durch die Systemverwaltung, in den Einrichtungsketten ebenso wie in der Kette ohne Einrichtung. Sie bleibt über die Audit-Frist hinaus gespeichert, damit der anerkannte Bruch anerkannt bleibt; gedeckt ist nur der benannte Bruch in der eigenen Kette, jeder andere Bruch bleibt offen. Der Eintrag enthält die anerkennende Person und ihre IP-Adresse wie jede Audit-Zeile, den Zeitpunkt, die Kennung der Bruchzeile, die Bruchart, den Vorgänger-Hash, eine Prüfsumme des Bruchs und eine Begründung als Freitext mit höchstens 1.000 Zeichen
- Dauerhaft ausgenommen (wie in der DSFA § 2.3, Frist 7): protokollierte Sicherheitsverstöße, System-Marker des Aufbewahrungslaufs und der Nachweis herausgegebener Berichtszeiträume. Letzterer enthält Zeitraum, Format und die auslösende Person; Empfänger und Zweck sind Freitextfelder mit höchstens 200 Zeichen je Wert; die Anwendung verwirft E-Mail- und Telefonmuster sowie wahrscheinliche Personennamen durch eine heuristische Prüfung (organisatorische Vorgabe: Organisation statt Ansprechperson eintragen)
- Einträge ohne Einrichtung: {{ auditlog_system_retention_months }} Monate installationsweit (0 = aus); dieselben dauerhaften Ausnahmen gelten
- Aufbewahrungssperren (Legal Hold) schützen Audit-Zeilen mit Einrichtung zu gesperrten Personen, Fällen und Ereignissen

Abgeschlossene Lösch-, Zusammenführungs- und Herabstufungsanträge werden nach
{{ deletion_request_retention_days }} Tagen hart gelöscht. Berichtigungsanträge
haben weiterhin keine technische Frist; Inhaltsredaktion folgt der Anonymisierung.
Monatsaggregate bleiben unbefristet als statistischer Restbestand erhalten.
