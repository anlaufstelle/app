# Informationspflichten für Beschäftigte (Art. 13/14 DSGVO, § 26 BDSG)

**Verantwortlicher:** {{ facility_name }}
**Erstellt:** {{ date }}
**Version:** 1.5 (Softwarestand v0.99.16, 2026-12-25)

---

## 1. Verantwortlicher und Datenschutzkontakt

{{ facility_name }}
[Adresse und Kontaktdaten eintragen]

Datenschutzbeauftragte:r:
[Name und Kontaktdaten eintragen]

## 2. Zwecke und Rechtsgrundlagen

Die Anwendung verarbeitet Beschäftigtendaten, soweit dies für Einrichtung,
Durchführung und Beendigung des Beschäftigungsverhältnisses sowie für einen
sicheren, nachvollziehbaren Systemzugang erforderlich ist:

- Benutzerkonto, Einrichtungszuordnung, Rollen und Berechtigungen verwalten;
- Anmeldung, Mehrfaktor-Authentifizierung und Kontosperren absichern;
- sicherheits- und fachbezogene Änderungen im Audit-Log nachweisen;
- Einladungs- und Sicherheitsnachrichten versenden.

Erfasst ein Dokumentationstyp die Dauer eines Kontakts, speichert die Anwendung
zu jedem Kontakt die Dauer und die erfassende Person.
{% time_budget active %}
Das Modul „Zeitbudget“ ist eingeschaltet: Die Dauer dient der Planung und
Auswertung von Fallarbeit. Führt ein aktiver Dokumentationstyp für Kontakte
ein Dauerfeld und ist er nicht von Berichten ausgenommen, fasst der Bericht
„Zeitauswertung“ Kontaktzeiten nach Kontaktart und Fallbezug zusammen, nicht
nach Mitarbeitenden.
{% end time_budget %}
{% time_budget retained %}
Das Modul „Zeitbudget“ ist ausgeschaltet oder ruht, weil das Modul „Fälle“
oder „Personen“ ausgeschaltet ist: Die Dauer dient weder Fallbudgets noch dem
Bericht „Zeitauswertung“ nach Kontaktart und Fallbezug.
{{ time_budget_records }} aus einer früheren Nutzung bleiben als Bestandsdaten
gespeichert; neue Angaben dieser Art speichert der Server nicht.
{% end time_budget %}
Berechtigte Rollen können Dauer und erfassende Person in der
Ereignisliste nebeneinander anzeigen und die Liste nach der erfassenden Person
filtern. Eine Leistungs- oder Verhaltenskontrolle einzelner Mitarbeitender ist
organisatorisch untersagt; die Anwendung verhindert sie technisch nicht.

Rechtsgrundlagen sind Art. 6 Abs. 1 lit. b DSGVO in Verbindung mit § 26 BDSG
für Zwecke des Beschäftigungsverhältnisses sowie Art. 6 Abs. 1 lit. c DSGVO
in Verbindung mit Art. 32 und Art. 5 Abs. 2 DSGVO für gesetzliche Nachweis-
und Sicherheitsmaßnahmen und Art. 6 Abs. 1 lit. f DSGVO für das Audit-Log.
Berechtigtes Interesse ist der Nachweis, wer wann auf besonders schutzbedürftige
Daten zugegriffen oder sie geändert hat. Soweit eine andere Rechtsgrundlage
erforderlich ist, ergänzt die Einrichtung sie vor Ausgabe dieser Information.

## 3. Datenkategorien

- Benutzername, Anzeigename, E-Mail-Adresse, Rolle und Berechtigung zur
  Bestätigung von Löschanträgen;
- Telefonnummer, Einrichtungszuordnung, Sprache und interne Kontonotiz, sofern
  diese Felder genutzt werden;
- eine persönliche Anzeigeeinstellung: ob Sie die Hausverbot-Details im Zeitstrom
  ausgeblendet haben, gespeichert als Prüfwert der ausgeblendeten Liste ohne
  Namen und Gründe; er wird beim Wiedereinblenden oder bei der nächsten Anzeige
  einer geänderten Liste gelöscht, nicht nach einer festen Frist;
- Passwort-Hash, MFA-Pflicht und -Geräte, verschlüsselte TOTP-Secrets,
  gehashte Wiederherstellungscodes und Sicherheitsfristen;
- Anmelde-, Sperr- und Audit-Daten wie Zeitpunkt, Aktion, Konto- und
  Einrichtungskennung sowie bei protokollierten Vorgängen die IP-Adresse;
- zu jedem von Ihnen dokumentierten Kontakt Ihr Konto als erfassende Person
  und, wenn der Dokumentationstyp sie erfasst, die Dauer des Kontakts.

Die Anwendung ist kein Personalverwaltungssystem. Lohn-, Krankheits-,
Leistungsbeurteilungs- oder sonstige Personalaktendaten gehören nicht in freie
Kontonotizen.

## 4. Empfänger und Übermittlungen

Zugriff erhalten nur die nach dem Rollenkonzept zuständigen Personen der
Einrichtung und die Systemadministration. Hosting-, E-Mail-, Tracker- oder
Backup-Dienstleister erhalten Daten nur im Rahmen der jeweils vereinbarten
Auftragsverarbeitung.

Drittlandübermittlungen: [keine / Dienst, Land und geeignete Garantie
eintragen]. Die Einrichtung führt eingesetzte Auftrags- und
Unterauftragsverarbeiter in ihrem AVV beziehungsweise in dessen § 6.

## 5. Speicherdauer

- Bei Ausscheiden wird das Konto deaktiviert. Die im VVT vorgesehene Löschung
  nach drei Jahren ist ein organisatorischer Prozess und wird von der
  Anwendung nicht automatisch erzwungen; gesetzliche Aufbewahrungspflichten
  oder ein dokumentierter Sperrgrund können entgegenstehen.
- Reguläre Audit-Log-Einträge werden {{ auditlog_retention_months }} Monate
  rollierend aufbewahrt. Der Wert `0` schaltet diese Löschung ab;
  Sicherheitsverstöße und technische Nachweismarker können dauerhaft
  ausgenommen sein. Einträge ohne Einrichtung (etwa fehlgeschlagene
  Anmeldungen unter einem unbekannten Benutzernamen, mit dem eingegebenen
  Namen und der IP-Adresse) werden nach {{ auditlog_system_retention_months }}
  Monaten installationsweit bereinigt (0 = aus). Ein aktiver Legal Hold
  schützt Audit-Zeilen zu gesperrten Personen, Fällen und Ereignissen.
  Die Anerkennung eines Audit-Kettenbruchs bleibt dauerhaft gespeichert, mit der
  Person, die sie erteilt hat, ihrer IP-Adresse und der Begründung.
- Sitzungen enden nach den konfigurierten Inaktivitäts- und Absolutfristen;
  abgelaufene Datenbank-Sitzungen werden täglich bereinigt.
- MFA-Geräte und Wiederherstellungscodes bestehen bis Widerruf, Verbrauch oder
  Löschung des Kontos.

## 6. Rechte

Beschäftigte haben nach Maßgabe der gesetzlichen Voraussetzungen insbesondere
Rechte auf Auskunft, Berichtigung, Löschung, Einschränkung der Verarbeitung,
Datenübertragbarkeit und Widerspruch sowie ein Beschwerderecht bei der
zuständigen Datenschutz-Aufsichtsbehörde.

**Widerspruchsrecht:** Soweit die Verarbeitung auf Art. 6 Abs. 1 lit. f DSGVO
beruht, können Beschäftigte ihr aus Gründen, die sich aus ihrer besonderen
Situation ergeben, jederzeit widersprechen (Art. 21 DSGVO).

Anlaufstelle für die Ausübung der Rechte:
[Kontakt und Verfahren eintragen]

## 7. Pflicht zur Bereitstellung und automatisierte Entscheidungen

Die für Konto und Berechtigungen erforderlichen Daten müssen bereitgestellt
werden, wenn die Anwendung dienstlich genutzt werden soll. Ohne sie ist ein
sicherer Zugang nicht möglich. Eine automatisierte Entscheidungsfindung oder
Profiling findet nicht statt.
