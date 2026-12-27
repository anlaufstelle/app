# Technische und Organisatorische Maßnahmen (Art. 32 DSGVO)

**Verantwortlicher:** {{ facility_name }} — Dokumentationssystem „Anlaufstelle"
**Erstellt:** {{ date }}
**Version:** 1.7 (Softwarestand v0.99.17, 2026-12-26)

---

## 1. Vertraulichkeit (Art. 32 Abs. 1 lit. b DSGVO)

### 1.1 Zutrittskontrolle
*Maßnahmen, die Unbefugten den Zutritt zu Datenverarbeitungsanlagen verwehren*

**Hosting/Server:**
- [ ] Rechenzentrum mit physischer Zugangskontrolle
- [ ] 24/7 Überwachung
- [ ] Zutrittsprotokollierung

**Büro/Einrichtung:**
- [ ] Abschließbare Räume
- [ ] Besucherregelung
- [ ] Sensibilisierung Mitarbeitende
- [ ] Geräteverschlüsselung und Bildschirmsperre auf allen Geräten mit Offline-Nutzung; keine geteilten Konten auf solchen Geräten

### 1.2 Zugangskontrolle
*Maßnahmen, die Unbefugte an der Nutzung der Systeme hindern*

**Authentifizierung:**
- [x] Benutzername und Passwort erforderlich
- [x] Passwort-Mindestlänge: 12 Zeichen
- [x] Passwortprüfung: Abgleich mit häufig verwendeten Passwörtern und mit Kontoangaben, keine rein numerischen Passwörter; bestimmte Zeichenklassen sind nicht vorgeschrieben
- [x] Kontosperrung nach 10 Fehlversuchen innerhalb von 15 Minuten je Konto und Quell-IP; die Sperre endet, sobald weniger als 10 gezählte Fehlversuche in den letzten 15 Minuten liegen (ohne neue Fehlversuche spätestens 15 Minuten nach dem letzten). Zusätzlich Ratelimits der Anmeldung (5 Versuche/Minute je IP, 10/Stunde je Benutzername). Das Systemadministrationskonto ist von der Sperre ausgenommen; Ratelimits bleiben wirksam, zusätzlich gilt die unten beschriebene Auth-Alarmierung.
- [x] Erzwungener Passwortwechsel bei Erstanmeldung
- [x] Zwei-Faktor-Authentifizierung (TOTP, ergänzend Passkeys) per Rollen-Default für alle Rollen verpflichtend (Administration sofort, übrige Rollen nach 30 Tagen Übergangsfrist), zusätzlich pro Benutzer oder einrichtungsweit erzwingbar; zeitbasierte Einmalcodes (30 s) via Authenticator-App
- [x] Passkeys/WebAuthn optional als zusätzlicher zweiter Faktor neben TOTP; Registrierung nur nach bestätigtem TOTP und in bereits 2FA-verifizierter Sitzung
- [x] Passkeys dienen nur als zweiter Faktor; kein passwordless Login: Ein Passkey ersetzt weder Passwort noch TOTP-/Backup-Code-Wiederherstellung
- [ ] Passwordless Login und eine einrichtungsweite Passkey-Pflicht sind bewusst auf eine spätere Ausbaustufe vertagt

**Auth-Alarmierung und 2FA-Audit:**

Bekannte `super_admin`-Konten mit und ohne Einrichtung erhalten ab zehn Fehlanmeldungen in 15 Minuten einen `SECURITY_VIOLATION`-Alarm mit `reason=super_admin_bruteforce`, sofort im Fehlanmeldepfad und als Heuristik im vollständigen `detect_breaches`-Lauf (planmäßig stündlich). Derselbe Alarm wird je Konto 24 Stunden dedupliziert. Es entsteht keine Kontosperre. Am normalen Login (`/login/`) erhalten weitere falsche Passwörter auch ab der Schwelle dieselbe Antwort wie bei jedem anderen Konto und bei einem unbekannten Namen, damit das Systemkonto nicht an der Antwort erkennbar ist; der Server schläft nicht, und ein Folgeversuch mit korrektem Passwort gelingt. Die bestehenden IP-/Benutzernamen-Ratelimits bleiben wirksam und können weiterhin auch korrekte Anmeldungen abweisen.

Erfolgreiche TOTP- und Passkey-Verifikation erzeugt `MFA_VERIFIED` mit der festen Methode `totp` oder `passkey`; Fehlgeschlagene Faktorprüfungen behalten `MFA_FAILED` bzw. `WEBAUTHN_FAILED`. Der Backup-Code-Verbrauch behält genau seine bestehende `BACKUP_CODES_USED`-Zeile. Für angemeldete Konten erzeugt eine abgewiesene POST-Anfrage zum Erneuern der Backup-Codes `MFA_BACKUP_REGENERATE_DENIED` mit einem festen Grund: `unverified_session` (Sitzung nicht mit dem zweiten Faktor bestätigt), `missing_totp` (kein bestätigtes TOTP-Gerät), `missing_confirmation` (Erneuerung nicht bestätigt), `missing_notification_address` (keine gültige E-Mail-Adresse für die Benachrichtigung), `invalid_password` (Passwort ungültig), `invalid_factor` (Authenticator- oder Backup-Code fehlt oder ist ungültig), `invalid_recovery_proof` (Nachweis der Anmeldung mit dem letzten Backup-Code fehlt oder ist nicht mehr gültig) oder `account_changed` (Konto während der Erneuerung geändert). Codes, TOTP-Secrets und Passkey-Assertions stehen nicht in diesen Audit-Details.

HTTP-429-Abweisungen schreiben `RATE_LIMITED` mit maskierter Pfadklasse und festem Grund `request_rate` sowie Nutzer und Einrichtung, soweit bereits bekannt. Unaufgelöste Pfade werden nur als `unresolved` erfasst; Body, Query und konkrete URL-Tokens bleiben aus den Details. Der Cache begrenzt die Spur auf eine Zeile je Pfadklasse und bekanntem Konto/Einrichtung in 60 Sekunden (anonym gemeinsam über alle Quell-IPs). Scheitert das Audit-Schreiben, bleibt die Antwort 429 und eine ebenso gedrosselte, inhaltsfreie Sicherheitszeile nennt Pfadklasse, Grund und bekannte Kennungen. Passkey-Fehler und abgewiesene Backup-Erneuerungen zählen zusätzlich als kritische Audit-Ereignisse; erfolgreiche Verifikation und gewöhnliche Drosselung lösen allein keine Compliance-Warnung aus.

**Session-Management:**
- [x] Automatische Abmeldung nach Inaktivität
- [x] Session-Cookies HTTPOnly
- [x] CSRF-Schutz

### 1.3 Zugriffskontrolle
*Maßnahmen zur Beschränkung auf autorisierte Daten*

**Rollenkonzept:**
| Rolle | Lesen | Schreiben | Löschen | Export | Admin |
|-------|-------|-----------|---------|--------|-------|
| Systemadministration | Alle Einrichtungen, nur lesend über die Verwaltungsoberfläche (`/admin-mgmt/`, mit Sudo) und den Systembereich (`/system/`); SYSTEM_VIEW protokolliert die Aufrufe im Systembereich und die Listen- und Detailansichten für alle registrierten Verwaltungsmodelle einschließlich Löschanträgen, Benutzern, Einstellungen, Audit-Log, Snapshots, Vorlagen, Organisation und Einrichtung; schlägt die Protokollierung fehl, wird die Ausgabe mit HTTP 403 gesperrt. Ereignisse und Ereignis-Historie zeigen im Admin nur Metadaten, keine Feldinhalte. | Keine Fachdaten | Nein | Nein | Installationsweit |
| Anwendungsbetreuung | Alle Sensitivitätsstufen (Normal, Erhöht, Hoch) | Alle | Personen: 4-Augen; Ereignisse und Fälle: 4-Augen bei „Mit Zusatzangaben“, sonst direkt; Dateien: direkt (Sofortlöschweg) | Ja | Ja (eigene Einrichtung) |
| Leitung | Alle Sensitivitätsstufen (Normal, Erhöht, Hoch) | Alle | Personen: 4-Augen; Ereignisse und Fälle: 4-Augen bei „Mit Zusatzangaben“, sonst direkt; Dateien: direkt (Sofortlöschweg) | Ja | Nein |
| Fachkraft | Bis Sensitivität „Erhöht“ | Alle für sie sichtbaren Ereignisse | Personen: Antrag (4-Augen); nur eigene Ereignisse und für sie sichtbare Fälle: 4-Augen bei „Mit Zusatzangaben“, sonst direkt; Dateien: kein Sofortlöschweg | Nein | Nein |
| Assistenz | Nur Sensitivität „Normal“, auch bei Personen der Stufe „Mit Zusatzangaben“ | Eigene | Nein | Nein | Nein |

Maßgeblich für das Lesen ist die höhere Sensitivität aus Dokumentationstyp und Feld, verglichen mit der Rolle. Die Kontaktstufe einer Person steuert die Sichtbarkeit nicht; sie wirkt auf die zulässigen Dokumentationstypen, die Vier-Augen-Löschung, die Protokollierung beim Öffnen einer Person der Stufe „Mit Zusatzangaben“ und die Aufbewahrungsfristen.

**Technische Umsetzung:**
- [x] Serverseitige Berechtigungsprüfung
- [x] Template-seitige Sichtbarkeitssteuerung
- [x] Vier-Augen-Freigabe im automatischen Aufbewahrungslauf für „Mit Zusatzangaben“ im Regelfall. Den Vorschlag legt der Lauf an. Die manuelle Freigabe braucht zwei verschiedene aktive Personen der eigenen Einrichtung, jeweils mit Rolle Leitung oder Anwendungsbetreuung und dem Recht „Löschbestätigung“. Die erste Freigabe lässt den Vorschlag ausstehend (PENDING, „1 von 2 Freigaben“); erst die zweite andere Person gibt ihn endgültig frei (APPROVED). Mit nur einem berechtigten Konto bleibt es bei „1 von 2“; die erste Freigabe allein erlaubt keine Löschung. Zurückstellen, Legal Hold (auch aus der Personen-, Fall- oder Ereignisakte) und Ablehnung verwerfen die erste Freigabe mit Audit; bei einem erneuten manuellen Freigabeweg sind wieder zwei Freigaben nötig. Die Einrichtung benennt mindestens zwei berechtigte Konten. Die Compliance-Karte „Genehmiger für den Aufbewahrungslauf“ prüft Rolle und Anzahl (0 = kritisch, 1 = Warnung, mindestens 2 = ok). Die Karte „Genehmiger für Löschanträge“ zählt weiterhin aktive Löschantragsberechtigte unabhängig von ihrer Rolle. Ausnahme: Die Einrichtung kann die Auto-Freigabe nach mehrfacher Zurückstellung ausdrücklich einschalten (Opt-in, standardmäßig aus); nach der konfigurierten maximalen Zahl von Zurückstellungen und Ablauf der Wiedervorlage genehmigt der Lauf ohne zweite Person. Hold und Art. 18 schützen auch diesen Weg.
- [x] 4-Augen-Prinzip für manuelle Löschungen von Personen sowie von Ereignissen und Fällen der Stufe „Mit Zusatzangaben“; Dateien vernichten Leitung und Anwendungsbetreuung über den Sofortlöschweg ohne zweite Person, ein aktiver Legal Hold oder ein Sperrvermerk nach Art. 18 DSGVO an der Person sperrt ihn
- Abweichend davon kann die Einrichtung die Auto-Freigabe ausdrücklich aktivieren (Opt-in, standardmäßig aus): Nach der konfigurierten maximalen Zahl von Zurückstellungen und Ablauf der Wiedervorlage genehmigt der Lauf den Vorschlag ohne zweite Person. Hold und Art. 18 schützen auch diesen Weg.
- [x] Sensitivitätsstufen pro Dokumentationstyp und Feld; ein Feld kann die Stufe seines Dokumentationstyps nur anheben
- [x] PostgreSQL Row Level Security (RLS) als Defense-in-Depth für alle direkt oder über Beziehungen einrichtungsbezogenen Tabellen; Policies verwenden `app.current_facility_id` und arbeiten ohne gesetzten Kontext fail-closed. Ausnahme: In Sitzungen der Systemadministration setzt die Anwendung zusätzlich `app.is_super_admin`; die Policies lassen dann einrichtungsübergreifende Zugriffe zu

### 1.4 Trennungskontrolle
*Maßnahmen zur getrennten Verarbeitung verschiedener Zwecke*

- [x] Mandantenfähigkeit: Logische Trennung durch Facility-Scoping
- [x] Separate Audit-Log-Tabelle
- [x] Getrennte Datenbanken für Entwicklung, Test und Produktion

### 1.5 Restrisiko nicht feldverschlüsselter Freitexte

> Diese Freitext-Felder folgen **nicht** dem Sensitivity/Encryption/Retention-Modell der Event-`data_json`-Felder. Klartext liegt facility-gescoped in der DB und im Backup (Backup ist AES-256-CBC verschlüsselt; DB selbst nicht).

Betroffen sind die Freitexte `Client.pseudonym`, `Case.title`,
`Episode.title`, `WorkItem.title`, `OutcomeGoal.title`,
`OutcomeGoal.description` und `Milestone.title`, die Begründungen
`DeletionRequest.reason` und `LegalHold.reason` sowie `AuditLog.detail`.
Pseudonym und Titel von Fall, Episode und Aufgabe tragen in den Online-Formularen
den Hinweis: kurz halten, keine Klarnamen und keine Angaben nach Art. 9 DSGVO;
eine technische Inhaltskontrolle ist das nicht. `OutcomeGoal.description`
steht weiterhin ohne Warnhinweis. Unverschlüsselte Ereignis-Notizen richten
sich nach der jeweiligen Feldkonfiguration und bleiben ebenfalls Klartext.

Personen-Notizen sowie Beschreibungen von Fall, Episode und Aufgabe liegen
in typgebundenen Standardfeldern in `data_json`, nicht in eigenen Textspalten.
Die fünf mitgelieferten Pakete verschlüsseln diese Standardfelder:
`client-notes` und `standard-description` sind erhöht, `workitem-details`
ist normal. Der Schutz gilt je nach Konfiguration des Feldes; eine Änderung
der Feldverschlüsselung kann ihn lockern. Assistenz sieht die normalen
Aufgabendetails, nicht die erhöhten Standardfelder von Person, Fall und Episode.
Daraus folgt keine Verschlüsselungszusage für alle Freitexte der Anwendung.

Die Anonymisierung einer Person (manuell oder durch den Aufbewahrungslauf,
auch in der k-anonymisierenden Variante) überschreibt alle hier genannten
statischen Freitexte außer `AuditLog.detail`: Pseudonym, Titel und
Zielbeschreibungen sowie die Begründungen der Löschanträge und
Aufbewahrungssperren zu dieser Person, ihren Fällen und Ereignissen, die
durch „[Anonymisiert]“ ersetzt werden. Die dynamischen Personen-, Fall-,
Episoden- und Aufgabenwerte werden geleert. Die Antrags- und Sperrzeilen
selbst (Status, beteiligte Personen, Zeitpunkte) werden bei der Anonymisierung
nicht gelöscht. Abgeschlossene Löschanträge mit Prüfzeitpunkt `reviewed_at`
werden nach der konfigurierten Frist `deletion_request_retention_days`
bereinigt. Bis zur Anonymisierung stehen die Begründungen im Klartext.

`AuditLog.detail` bleibt als Teil des HMAC-verketteten Protokolls unverändert
bestehen, bis die Audit-Frist abläuft (Ausnahmen: Löschkonzept § 3.3), und wird
beim Schreiben minimiert. Die Standardfelder werden dagegen nach ihrer
aktuellen Feldkonfiguration verschlüsselt.
Das verbleibende organisatorische
Risiko ist bei Einweisung, Datenminimierung und regelmäßiger TOM-Prüfung zu
berücksichtigen.

---

## 2. Integrität (Art. 32 Abs. 1 lit. b DSGVO)

### 2.1 Weitergabekontrolle
*Schutz bei Übertragung und Transport*

- [x] HTTPS/TLS für alle Verbindungen
- [x] HSTS aktiviert
- [x] Feldverschlüsselung für sensible dynamische Daten und TOTP-Secrets mit Fernet/MultiFernet; Schlüssel getrennt von der Datenbank und ohne Datenverlust rotierbar
- [x] File-Vault: Anhänge werden vor der Ablage in Fernet-Chunks verschlüsselt; Originaldateinamen liegen ebenfalls Fernet-verschlüsselt vor
- [x] Schlüssel getrennt von Datenbank (Umgebungsvariable)
- [x] Schlüsselrotation ohne Datenverlust (MultiFernet) für Datenbankfelder (`reencrypt_fields`) und Dateianhänge (`reencrypt_files`); Altschlüssel erst nach ungefilterter Primärschlüssel-Prüfung (`reencrypt_files --verify`), Klärung nicht erfasster Import-/Staging-Dateien und Ablauf betroffener lokaler/Off-Site-Backups entfernen, Prozesse neu starten und ungefiltert erneut prüfen. Ein Schlüsselring je Installation, keine Einrichtungsschlüssel; das Manifest dokumentiert Fortschritt, keine Integrität.
- [x] Browser-seitige Verschlüsselung offline gehaltener Inhalte mit AES-GCM-256; Schlüsselableitung per PBKDF2 (600 000 Iterationen, SHA-256) aus Passwort und User-Salt
- [x] Der Schlüssel ist non-extractable und liegt als `CryptoKey` in einer eigenen IndexedDB des Browsers (`anlaufstelle-crypto`), damit Neuladen sowie Tab-, Browser- und Geräteneustart die Offline-Daten nicht unbrauchbar machen. „Non-extractable“ verhindert den Export der Schlüsselbytes über WebCrypto, nicht das Entschlüsseln mit dem gespeicherten Schlüssel im Browser dieses Geräts
- [x] **Offline-Schlüssel und Widerrufsprüfung**. Der aus Passwort und Server-Salt abgeleitete non-extractable `CryptoKey` bleibt in der Browser-IndexedDB gespeichert und übersteht Tab-, Browser- und Geräteneustart. „Non-extractable“ verhindert den Export über WebCrypto; der Schutz des gespeicherten Schlüssels gegen Zugriff auf das Browserprofil hängt an **Geräteverschlüsselung und Bildschirmsperre**, die für Offline-Geräte verpflichtend sind. Beim Ableiten wird eine absolute Frist eingefroren: `session_absolute_hours` der Einrichtung (Vorgabe 12 Stunden). Aktivität und Navigation verlängern sie nicht. Die Anwendung prüft beim Laden, vor Entschlüsselung/Speicherung/Replay, bei Tab-Rückkehr und im 60-Sekunden-Intervall. Am Ablauf entzieht sie den Schlüssel und zeigt „Offline-Schlüssel abgelaufen — bitte online anmelden“; ungesendete Arbeit bleibt verschlüsselt erhalten und wird nach erneutem Online-Login mit unverändertem Passwort und Salt wieder lesbar. Das Leerlauffenster gilt zusätzlich. Fehlende oder ungültige Ablaufdaten sperren den Zugriff; Bundles ohne gültiges `expiresAt` gelten als abgelaufen. Ein beobachteter Rücksprung der Geräteuhr sperrt den Schlüssel; eine manipulierbare Geräteuhr bleibt dennoch ein Restrisiko. Bei ausgeschalteter Anwendung erfolgt kein Schlüsselentzug per Fernlöschung.
- [x] Meldet die Widerrufsliste einen HTTP-/Netz-/Verarbeitungsfehler (auch 500/429) oder liefert sie eine ungültige Antwortstruktur, bleiben Queue- und Edit-Replay ausgesetzt: „Synchronisation wartet auf Widerrufsprüfung“. Der Sperrzustand wird in der lokalen IndexedDB gespeichert. Zusätzlich braucht jeder Replay-Lauf eine eigene frische, strukturell gültige, erfolgreich angewandte und persistierte Widerrufsprüfung; eine frühere Freigabe erlaubt keinen späteren Lauf oder anderen Tab, auch wenn Metadatenschreiben und Ersatzlöschung gleichzeitig scheitern. Fehlende oder unlesbare Metadaten sperren den Replay; auch nach einem Lesefehler ist eine neue erfolgreiche Prüfung nötig. Der nächste Sync-Lauf prüft erneut, ebenso ein direktes Speichern aus der Offline-Akte. Bei fehlgeschlagener Prüfung bleibt ungesendete Arbeit verschlüsselt erhalten. Die bestehenden Idempotenz-Schlüssel bleiben erhalten, und die Server-Gates (422 für widerrufene Personen, 409 für Statuskonflikte) bleiben verbindlich. Geräteverschlüsselung ersetzt diese Server-Prüfungen nicht.
- [x] Verschlüsselt sind die Inhalte; Ordnungsmerkmale (Datensatz- und Personen-IDs, Bearbeitungsstatus, Zeitstempel, Ziel-Adressen der Sende-Warteschlange) liegen unverschlüsselt daneben
- [x] Abmelden löscht Schlüssel und Offline-Speicher, auch ungesendete Arbeit; ein Passwortwechsel ebenso (bei ungesendeter Arbeit fragt die Anwendung vorher nach). Nach Ablauf der Leerlaufzeit löscht die Anwendung beim nächsten Ausführen den Schlüssel; ungesendete Arbeit bleibt verschlüsselt erhalten und wird nach erneuter Anmeldung nur wieder lesbar, wenn Passwort und Offline-Salt des Kontos unverändert sind; den Salt erneuert der Server bei Rollenwechsel und Deaktivierung, eine Passwortänderung (auch das Zurücksetzen) ändert die Schlüsselableitung ohnehin — danach ist der alte Bestand nicht mehr entschlüsselbar (zwischengespeicherte Daten werden verworfen, ungesendete Einträge als nicht zustellbar angezeigt). Ohne ungesendete Arbeit wird auch der Offline-Speicher gelöscht. Schließen des Tabs oder Browsers und ein Geräteneustart sind kein Löschweg (Einzelheiten: DSFA § 4.1)

### 2.2 Eingabekontrolle
*Nachvollziehbarkeit von Dateneingaben*

- [x] Audit-Log für sicherheitsrelevante Aktionen
- [x] Ereignis-Historie für Änderungsnachverfolgung: Jede Fassung wird angehängt und im laufenden Betrieb nicht überschrieben. Der Aufbewahrungslauf redigiert die Werte früherer Fassungen nach `eventhistory_detail_months` — die jüngste Fassung eines nicht gelöschten Ereignisses behält ihre Werte, Fassungen gelöschter Ereignisse und anonymisierter Personen redigiert er ohne Frist — und löscht redigierte Fassungen nach `eventhistory_chronicle_months`; Fassungen unter einem Legal Hold überspringt er. Jede Redaktion hinterlässt einen dauerhaften Nachweis (`EVENT_HISTORY_REDACTED`) im Audit-Log. Bereits erzeugte Sicherungsstände erreicht die Redaktion nicht
- [x] Benutzer- und Zeitstempel bei allen Datensätzen
- [x] Malware-Scanning der Dateianhänge an Ereignis, Person und Fall (ClamAV) vor der Verschlüsselung — fail-closed bei nicht erreichbarem Scanner. Dateien des CSV-Imports und hochgeladene Konfigurationspakete werden nicht gescannt
- [x] Protokollierung der Datei-Vorgänge im AuditLog: Hochladen und Ersetzen (`ATTACHMENT_UPLOAD`, Modus Hinzufügen bzw. Ersetzen), Herunterladen (`DOWNLOAD`), Entfernen und Vernichten (`ATTACHMENT_DELETE`)
- [x] Optimistic Locking für Client, Case, WorkItem, Settings und Event — verhindert stilles Überschreiben bei parallelen Bearbeitungen

---

## 3. Verfügbarkeit und Belastbarkeit (Art. 32 Abs. 1 lit. b, c DSGVO)

- [x] Betriebsskripte für konsistente Backups von Datenbank und Medien unter einer PostgreSQL-Administrationsrolle, die FORCE RLS vollständig sichern kann
- [x] Datenbank- und Medienarchive werden mit AES-256-CBC/PBKDF2 verschlüsselt und durch ein getrenntes HMAC-SHA256-Sidecar vor Manipulation geschützt; Restore und Verifikation prüfen das HMAC vor der Entschlüsselung
- [x] Lokale Rotation in tägliche, wöchentliche und monatliche Sicherungsstände: `backup.sh` entfernt einen Stand beim nächsten erfolgreichen Lauf, sobald er ein Alter von mindestens 8/29/91 vollen Tagen erreicht hat (Altersgrenze, keine feste Höchstfrist); nach einem fehlgeschlagenen Off-Site-Abgleich setzt `backup.sh` die lokale Rotation bis zum nächsten erfolgreichen Abgleich aus
- [ ] Aufbewahrungsregel am Off-Site-Ziel mit einer Höchstfrist von 12 Monaten ab Erstellung des Sicherungsstands einschließlich Versionen und Snapshots festgelegt und eingerichtet, im Löschkonzept und in den Informationspflichten dokumentiert und tatsächlichen Ablauf nachgewiesen — Off-Site-Kopien löscht `backup.sh` nicht; der App-Host erhält dort keine Löschrechte
- [ ] Einrichtungsspezifische Zeitplanung, Offsite-Kopie und regelmäßige Restore-Übung dokumentiert und geprüft
- [ ] Disaster-Recovery-Plan
- [ ] Redundante Infrastruktur

---

## 4. Verfahren zur regelmäßigen Überprüfung (Art. 32 Abs. 1 lit. d DSGVO)

- [ ] Jährliche Überprüfung der TOMs
- [ ] Penetrationstests
- [ ] Schulungen Mitarbeitende (jährlich)
- [ ] Überprüfung der Zugriffsrechte (quartalsweise)
