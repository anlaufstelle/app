# Datenschutz / DSGVO — Wegweiser

> **Wegweiser, kein Inhalts-Silo.** Diese Seite verlinkt je DSGVO-Thema die maßgebliche Quelle (ADR, Vorlage, Code, FAQ) — sie erklärt die Mechanik nicht erneut. **Bei Widerspruch gilt der Code** (bzw. ADR/Vorlage), nicht diese Übersicht.
>
> **Pflege:** Kommt eine neue datenschutzrelevante ADR hinzu, hier eine Zeile ergänzen.

**Audience-Tags:** **[Auditor]** Nachweis/Entscheidung · **[Dev]** Code/Architektur · **[Träger]** Bedienung/Betrieb. Tags stehen nur, wo sie real zutreffen.

## A. Grundsätze der Verarbeitung (Art. 5 DSGVO)

| Grundsatz | Verweis | Für |
|---|---|---|
| Art. 5(1)(b) Zweckbindung — Suchraum | [ADR-043](adr/043-suchraum-volltextsuche.md) — Suchanfragen werden bewusst **nicht** protokolliert (Begründung + Restrisiko), der Fall-Rahmen bleibt bewusst für alle Fachkräfte offen; fünf Regeln für jede Erweiterung des Suchraums | [Auditor] [Dev] |
| Art. 5(1)(c) Datenminimierung | [ADR-023](adr/023-k-anonymization-statistik.md) · [`external_report.py`](../src/core/reporting/external_report.py) · [Berichtsdarstellung nach dem Schutz](security-notes.md#berichtsdarstellung-nach-dem-schutz) | [Auditor] [Dev] |
| Art. 5(1)(e) Speicherbegrenzung | [ADR-021](adr/021-retention-modell.md) · **Dateianhänge:** `DocumentType.retention_days` ist **event-only** — personen- und falleigene Dateien haben keine eigene Frist, sie folgen dem Owner-Lebenszyklus ([ADR-039](adr/039-owner-generische-dateianhaenge.md)) | [Auditor] [Dev] [Träger] |
| Art. 5(1)(e) Speicherbegrenzung — Übergabenotiz | **Manuelle Schichtnotiz** (#2042): eigene, bewusst kurze Frist `Settings.retention_handover_notes_days` (Vorgabe 90 Tage), **physische** Löschung durch `enforce_retention` ([`retention/enforcement.py`](../src/core/retention/enforcement.py)) — kein Papierkorb, kein Legal Hold. Siehe Abschnitt „Übergabenotiz" unten | [Auditor] [Dev] [Träger] |
| Art. 5(1)(f) Integrität & Vertraulichkeit | [ADR-006](adr/006-fernet-field-encryption.md) · [ADR-007](adr/007-auditlog-append-only.md) · [ADR-014](adr/014-encrypted-file-vault.md) · [security-notes.md](security-notes.md) | [Auditor] [Dev] |
| Art. 5(2) Rechenschaftspflicht | [ADR-007](adr/007-auditlog-append-only.md) · [VVT](../src/core/dsgvo_templates/verarbeitungsverzeichnis.md) · **was das Audit-Log nicht protokolliert** (gewöhnliche Listen-, Detail- und Suchaufrufe): [ADR-043](adr/043-suchraum-volltextsuche.md), [Admin-Guide § 7.4](admin-guide.md#74-audit-log) | [Auditor] |

## B. Betroffenenrechte (Art. 12–22 DSGVO)

Unter **Datenschutz → Betroffenenrechte** finden Leitung und Anwendungsbetreuung gespeicherte Personen nach Pseudonym, auch wenn das Modul **Personen** ausgeschaltet ist (Anonymbetrieb). Dort stehen Auskunft und Datenexport, Berichtigung, Löschantrag, Einschränkung und Legal Hold bereit; Auskunft und Export verlangen eine erneute Anmeldung. Aufbewahrungsfristen und bestehende Holds gelten im Anonymbetrieb weiter. Die Auskunft führt Anhänge mit ihren Metadaten auf, die Datei selbst gibt nur der Download in der Akte heraus. Ist dafür das Modul **Dateien** oder das Modul des Datensatzes ausgeschaltet, schaltet die Anwendungsbetreuung es für die Herausgabe vorübergehend ein.

Die zugrunde liegenden Verfahren betreffen Anhänge, Berichtigung, Suche, Falllöschung, Zusammenführung und Altersgruppen. [ADR 039](adr/039-owner-generische-dateianhaenge.md), [ADR 041](adr/041-berichtigungsworkflow-intern.md), [ADR 043](adr/043-suchraum-volltextsuche.md), [ADR 044](adr/044-fall-loeschpfad.md), [ADR 045](adr/045-personen-merge.md), [ADR 047](adr/047-altersgruppen-systemweit-fix.md).

| Recht | Verweis | Für |
|---|---|---|
| Art. 13/14 Informationspflichten | [Informationspflichten](../src/core/dsgvo_templates/informationspflichten.md) | [Träger] [Auditor] |
| Art. 15 Auskunft | Personen-Datenexport JSON/PDF ([`ClientDataExportJSONView`/`ClientDataExportPDFView`](../src/core/views/clients.py)) · **maßgeblich für Umfang und die bewussten Ausschlüsse: [Admin-Guide § 7.6](admin-guide.md#umfang-der-auskunft-art-15)** · enthält (#1738) auch **Anhang-Metadaten** aller drei Owner (Dateiname, Größe, Typ, Versionskette; **keine** Binärinhalte) und (#1796) auch **Berichtigungsanträge** (Art. 16, [ADR-041](adr/041-berichtigungsworkflow-intern.md)) in allen Status · [FAQ §C](faq.md#c-rollen--datenschutz) | [Träger] [Dev] |
| Art. 16 Berichtigung | [ADR-013](adr/013-dsgvo-art16-no-selfservice.md) — bewusst kein Self-Service | [Auditor] [Dev] |
| Art. 17 Löschung | [ADR-021](adr/021-retention-modell.md) (Soft-Delete-Strategien, realer Fristen-Zuschnitt, k-Anon-Retention inkl. Freitext-Kaskade #1094) · [`core/retention/`](../src/core/retention/) · **Dateianhänge:** **vier** physische Löschpfade — (1) Owner-Lebenszyklus: personen- und falleigene Dateien fallen mit der Klienten-Anonymisierung (Papierkorb-Frist `client_trash_days`), inkl. `.enc` auf **beiden** Anonymisierungspfaden (`anonymize_client` und K-Anon-Bridge, Paritäts-Guard); (2) Tilgung eines einzeln gelöschten Falls (`anonymize_case`): falleigene Dateien fallen, sobald der Fall aus dem Papierkorb getilgt wird — sofort durch die Anwendungsbetreuung oder nach Ablauf von `client_trash_days`; (3) Ereignis-Löschung/Retention (`delete_attachments_for`); (4) #1874: das **nutzer-getriggerte ersatzlose Löschen** einer einzelnen Versionskette durch Leitung/Anwendungsbetreuung (`purge_attachment_chain`, Zeilen + Marker + `.enc`, gesperrt bei aktivem Legal Hold oder Sperrvermerk nach Art. 18 an der Person) — der einzige Pfad, der eine einzelne irrtümlich hochgeladene Datei sofort beseitigt, ohne den ganzen Datensatz mitzunehmen. [ADR-039](adr/039-owner-generische-dateianhaenge.md) · **Restrisiken:** das append-only Audit-Log wird nicht mitredigiert — [security-notes.md § Audit-Log-Restdaten](security-notes.md#audit-log-restdaten-überleben-die-art-17-löschung-issue-1753); Medien-Backups überleben das ersatzlose Löschen — [security-notes.md § Medien-Backups](security-notes.md#medien-backups-überleben-das-ersatzlose-löschen-einer-datei-issue-1874) | [Auditor] [Dev] [Träger] |
| Art. 18 Einschränkung | **Sperrvermerk an der Person** (#2045): Flag `processing_restricted` + Rechtsgrund (Art. 18 Abs. 1 lit. a–d) + gesetzt durch/am · Write-Gate in [`services/client/restriction.py`](../src/core/services/client/restriction.py) als Spiegel von `resolve_writable_client` — Speicherung bleibt erlaubt (Art. 18 Abs. 2), inhaltliche Nutzung/Änderung ist gesperrt, **Ausnahme** der Berichtigungsworkflow ([ADR-041](adr/041-berichtigungsworkflow-intern.md)) · Aufhebung vier-äugig oder durch die Leitung, auditiert (`PROCESSING_RESTRICTED`/`PROCESSING_RESTRICTION_LIFTED`) · **Nicht zu verwechseln mit dem Legal Hold** ([`legal_holds.py`](../src/core/retention/legal_holds.py)): der blockiert die *Löschung* (Art. 17 Abs. 3), dieser Vermerk die *Nutzung*. Die Unterrichtungspflicht vor dem Aufheben (Art. 18 Abs. 3) bleibt organisatorisch. | [Auditor] [Dev] [Träger] |
| Art. 20 Datenübertragbarkeit | über den maschinenlesbaren Personen-JSON-Export — **identische Datenbasis wie Art. 15** (derselbe Export, gleiche Ausschlüsse, [Admin-Guide § 7.6](admin-guide.md#umfang-der-auskunft-art-15)); kein dedizierter Übertragbarkeits-Workflow | [Träger] |

## C. Technische & organisatorische Maßnahmen (Art. 25, 32 DSGVO)

| Maßnahme | Verweis | Für |
|---|---|---|
| Art. 25 Privacy by Design/Default | [ADR-005](adr/005-facility-scoping-and-rls.md) — Facility-Scoping + RLS | [Auditor] [Dev] |
| Art. 25 Datenminimierung beim Upload | **Metadaten-Bereinigung der Bild-Anhänge** (#2128): `strip_image_metadata` in [`services/file_vault/policy.py`](../src/core/services/file_vault/policy.py) re-encodiert JPEG/PNG/WebP/TIFF vor der Verschlüsselung und entfernt dabei EXIF (inkl. **GPS-Aufnahmeort**, Gerätekennung, Aufnahmezeit, eingebettetes Vorschaubild), PNG-Textchunks und XMP/IPTC — die Orientierung bleibt als Pixel-Rotation erhalten, das ICC-Profil bleibt. Maßgeblich ist der per Magic-Bytes erkannte Typ, nicht die Endung; ein als Bild erkannter Inhalt unter einer Nicht-Bild-Endung wird fail-closed abgewiesen (`mime_mismatch`), ebenso ein nicht dekodierbares Bild (`image_undecodable`). Immer aktiv, kein Schalter. **Grenzen:** (1) PDF-/OOXML-Dokumentmetadaten (`/Author`, `dc:creator` — Beschäftigten-Klarnamen) werden **nicht** bereinigt; (2) GIF und BMP bleiben byte-identisch — GIF89a-Comment-/XMP-Extensions und BMP-v5-ICC bleiben also erhalten (ein Re-Encode veränderte Palette und Animation; Empfehlung: `gif`/`bmp` nicht freischalten). | [Auditor] [Dev] [Träger] |
| Art. 32 Verschlüsselung at rest | [ADR-006](adr/006-fernet-field-encryption.md) (Felder) · [ADR-014](adr/014-encrypted-file-vault.md) (Datei-Vault, Fernet/AES-128) — **je Owner identisch**: Dateien an Ereignis, Person und Fall laufen durch dieselbe Pipeline (Virenscan → Verschlüsselung → Speicherpfad), [ADR-039](adr/039-owner-generische-dateianhaenge.md) | [Auditor] [Dev] |
| Art. 32 Zugriffskontrolle | [ADR-005](adr/005-facility-scoping-and-rls.md) (RLS) · [ADR-018](adr/018-rollenmodell-superadmin.md)/[ADR-020](adr/020-three-role-postgres-model.md) (Rollen) · [ADR-015](adr/015-mfa-totp.md) (MFA) | [Auditor] [Dev] |
| Art. 32 Integrität/Nachvollziehbarkeit | [ADR-007](adr/007-auditlog-append-only.md) — AuditLog append-only | [Auditor] [Dev] |
| Art. 32 Offline-Daten | [ADR-022](adr/022-offline-snapshot-keys.md) — Offline-Snapshot & -Keys, verschlüsselte IndexedDB; [DSFA-/TOM-Einordnung des Offline-Pfads](adr/022-offline-snapshot-keys.md#dsfa-tom-einordnung-des-offline-pfads-1343) | [Dev] [Auditor] |
| Art. 32 Mitschauen-/Shoulder-Surfing-Schutz | **Quick-Exit + Sichtschutz** (#2136): Knopf „Schnell verlassen" auf jeder angemeldeten Seite plus `Strg`+`Umschalt`+`X` / `Umschalt`+`Esc` — verdeckt den Inhalt, beendet die Sitzung serverseitig (`POST /logout/` per Beacon, `Clear-Site-Data`) und navigiert auf die einrichtungsweit konfigurierte neutrale Adresse (`Settings.quick_exit_url`); ein Zurück aus dem bfcache verdeckt und lädt neu. Opt-in-Sichtschutz bei Fokus-/Tab-Wechsel (`Settings.privacy_screen_on_blur`), Freigabe nur durch Klick oder Taste. Offline greift derselbe Weg ohne Server-Logout: Sitzungsschlüssel verwerfen, dazu 48-h-Revocation und Boot-Wipe ([ADR-022](adr/022-offline-snapshot-keys.md)). Beide Felder auditiert (`SETTINGS_CHANGE`), der Auslöser selbst bewusst **nicht** (Zweck ist der Schutz der Person, nicht Rechenschaft über ihr Verhalten). **Benannte Restrisiken** (Zweitgutachten zu #2136, ausführlich in [threat-model.md](threat-model.md)): frühere Verlaufseinträge derselben Sitzung bleiben mit Pfad **und Seitentitel** (Personenseiten führen das Pseudonym im Titel) in der Browser-Chronik — `location.replace` ersetzt nur den letzten Eintrag, und Browser-Verlauf ist per JavaScript nicht löschbar; ein zweiter offener Tab behält seinen bereits gerenderten Inhalt bis zur nächsten Navigation (sein lokaler Schlüssel wird nur bei nachgewiesener Löschung im auslösenden Tab mitgesperrt); die Löschung des persistenten Offline-Schlüssels wird vor dem Verlassen abgewartet, aber gedeckelt (500 ms) — gelingt sie nicht, bleibt der Schlüssel bis zum nächsten Abmelden, zum Idle-Wipe (#1324) oder zum Ablauf der 48-h-Offline-Berechtigung bestehen; bleibt der Logout-Beacon bei einem Netzabriss liegen, endet die Server-Sitzung erst über die Zeitgrenzen aus #1858/#1868 | [Auditor] [Träger] [Dev] |

## D. Auftragsverarbeitung & Nachweisdokumente (Art. 28, 30, 35 DSGVO)

| Dokument | Verweis | Für |
|---|---|---|
| Art. 28 Auftragsverarbeitungsvertrag | [AV-Vertrag](../src/core/dsgvo_templates/av-vertrag.md) | [Träger] |
| Art. 30 Verzeichnis von Verarbeitungstätigkeiten | [VVT](../src/core/dsgvo_templates/verarbeitungsverzeichnis.md) | [Träger] [Auditor] |
| Art. 35 Datenschutz-Folgenabschätzung | [DSFA](../src/core/dsgvo_templates/dsfa.md) | [Träger] [Auditor] |
| Art. 5(1)(e) / Art. 17 Löschkonzept | [Löschkonzept](../src/core/dsgvo_templates/loeschkonzept.md) | [Träger] [Auditor] |
| Art. 13/14 / § 26 BDSG Beschäftigten-Information | [Beschäftigten-Information](../src/core/dsgvo_templates/mitarbeiter_informationspflichten.md) | [Träger] |
| TOM (Gesamtübersicht) | [TOM](../src/core/dsgvo_templates/toms.md) | [Träger] [Auditor] |
| App-Feature „DSGVO-Paket" (Bündel-Download) | [`DSGVOPackageView`](../src/core/views/dsgvo.py) · [`generate_dsgvo_package`](../src/core/management/commands/generate_dsgvo_package.py) | [Träger] [Dev] |

## D2. Öffentliche Demo-Instanz — Web-Analyse & Sitzungsaufzeichnung (Refs #1604)

> Betrifft **ausschließlich** die öffentliche Demo `demo.anlaufstelle.app`, **nicht** das Self-Host-Produkt. Selbst gehostete Träger-Instanzen betreiben kein Umami/Tracking.

| Aspekt | Regelung | Für |
|---|---|---|
| Rechtsgrundlage | Art. 6(1)(a) — **Opt-in-Einwilligung**: Tracking/Recording/Heatmap starten technisch **erst nach Zustimmung** (kein stilles Tracking); Ablehnen ist möglich | [Auditor] [Träger] |
| Umfang | Umami-Web-Analyse **inkl. Session-Recording + Heatmap** (self-hosted; Endpoint per Deploy-Env konfiguriert, #1701, und in der Datenschutzerklärung der Demo benannt); **nur nach Login**, **nicht** auf der Anmeldeseite | [Auditor] [Dev] |
| Datenbestand | ausschließlich **synthetische Seed-Daten** (stündlicher Reset) — keine realen Betroffenendaten | [Auditor] |
| Rechtstexte | eigene Demo-Seiten `/imprint/` + `/privacy-policy/` (#1641; Inhalte als Deploy-Overlay des Betreibers, im Demo-Footer + Consent-Banner verlinkt) | [Träger] |
| Technik / CSP-Scoping | Consent-Gate [`umami-consent.js`](../src/static/js/umami-consent.js) · CSP-Freigabe eng gescoped [`DemoUmamiCSPRelaxMiddleware`](../src/core/middleware/demo_umami_csp_relax.py) · [security-notes.md](security-notes.md#eng-gescopte-ausnahme--umami-analytics-auf-der-demo-issue-1604) · [ADR-022 § (c)](adr/022-offline-snapshot-keys.md#dsfa-tom-einordnung-des-offline-pfads-1343) | [Dev] [Auditor] |

## D3. Übergabenotiz (manuelle Schichtnotiz, Refs #2042)

Die Übergabe zeigt ein Freitextfeld je Schicht — die subjektive Mitteilung der abgebenden an die übernehmende Kraft. Die Datenschutz-Einordnung steht hier vollständig, weil sie an mehreren Stellen bewusst vom übrigen Datenmodell abweicht.

Schaltet die Anwendungsbetreuung das Modul aus, entfallen Anzeige und Bearbeitung. Vorhandene Notizen bleiben bis zum Fristablauf verschlüsselt. Schlüsselrotation und Bereinigung laufen weiter. Das DSGVO-Paket weist die Frist aus.

| Aspekt | Regelung | Für |
|---|---|---|
| Datenkategorie | Unstrukturierter Freitext einer Beschäftigten über den Schichtverlauf. **Kein Klientenbezug im Schema** — das Modell `ShiftHandoverNote` trägt keinen Client- oder Fall-Fremdschlüssel; neben Einrichtung, Schichtdatum und Zeitfenster verweist es auf die verfassende und die zuletzt ändernde Beschäftigte (`author`, `updated_by`; beim Löschen des Kontos auf leer gesetzt). Der Text *kann* Personen benennen; Nutzerhandbuch und Feldhinweis verlangen deshalb dieselben Pseudonyme wie in der übrigen Dokumentation | [Auditor] [Träger] |
| Zweck | Übergabe zwischen zwei Diensten (Art. 6(1)(f) bzw. die Rechtsgrundlage der Fachdokumentation des Trägers) — die Notiz ersetzt keine Falldokumentation und ist kein Ort für Diagnosen oder Bewertungen | [Träger] [Auditor] |
| Art. 32 Verschlüsselung at rest | Fernet-Feldverschlüsselung wie die Begründung eines Berichtigungsantrags ([ADR-006](adr/006-fernet-field-encryption.md)); die Spalte trägt nie Klartext, und der achte Pfad der Schlüsselrotation (`reencrypt_fields`) erfasst sie | [Auditor] [Dev] |
| Art. 32 Zugriffskontrolle | Lesen **und** Schreiben erst ab Fachkraft (`staff`/`lead`/`facility_admin`); die Assistenz erreicht die Übergabe, sieht die Notiz aber nicht — auch keinen Platzhalter. Row-Level-Security wie jede facility-eigene Tabelle ([ADR-005](adr/005-facility-scoping-and-rls.md)) | [Auditor] [Dev] |
| Art. 5(1)(e) Speicherbegrenzung | `Settings.retention_handover_notes_days`, Vorgabe **90 Tage** ab der letzten Änderung. `enforce_retention` löscht **physisch** (kein Papierkorb, keine Anonymisierungsstufe). Es gibt **keinen** Legal-Hold-Zieltyp für Übergabenotizen — Holds sichern Personen-, Fall- und Ereignisakten für ein laufendes Verfahren; die Grenze steht im Hold-Kontrakt in [security-notes.md](security-notes.md) | [Auditor] [Dev] [Träger] |
| Art. 5(2) Rechenschaft — **manuelles** Anlegen/Ändern/Löschen | Jede Handlung einer Fachkraft erzeugt **je Notiz eine** Audit-Zeile (`HANDOVER_NOTE_CREATED`/`_UPDATED`/`_DELETED`). Das `detail` trägt ausschließlich Schichtdatum, Zeitfenster-Bezeichnung und die Feldliste `["note"]` — **nie den Text** | [Auditor] [Dev] |
| Art. 5(2) Rechenschaft — **Fristablauf** | Der nächtliche Aufbewahrungslauf schreibt bewusst **keine** Zeile je Notiz, sondern **eine aggregierte Retention-Entscheidung** je Lauf und Einrichtung (`DELETE`, Kategorie `handover_notes`, mit Anzahl und geltender Frist — Muster `enforce_activities`). Wer wissen will, welche einzelne Notiz verfallen ist, findet das dort **nicht**: das ist der Preis der Datenminimierung im append-only Log, nicht ein Versehen | [Auditor] [Dev] |
| Zeitfilter-Löschung | Ein Zeitfenster mit noch vorhandenen Notizen ist **nicht löschbar** (`on_delete=PROTECT`). Damit gibt es keinen dritten, unauditierten Weg, auf dem Übergabewissen verschwindet — die Konfiguration lässt sich erst aufräumen, wenn die Frist der Notizen abgelaufen ist | [Auditor] [Träger] [Dev] |
| **Bewusster Ausschluss:** Art. 15 Auskunft | Die Notiz ist **nicht** Teil des Personen-Datenexports. Ohne Klienten-Fremdschlüssel gibt es keine belastbare Zuordnung „diese Notiz betrifft diese Person"; eine Volltextsuche über verschlüsselte Freitexte zur Auskunftserstellung wäre eine neue, breitere Verarbeitung. Der Ausgleich ist die kurze Frist plus die Pseudonym-Vorgabe. Wird im Einzelfall dennoch eine Notiz zu einer Auskunft angefordert, ist das ein **organisatorischer** Vorgang des Trägers | [Auditor] [Träger] |
| **Bewusster Ausschluss:** Suche | Die Notiz fließt in keinen Suchindex und ist über die Suche nicht auffindbar — der Suchraum umfasst `Client.pseudonym`, `Case.title` und die Suchindizes `Event.search_text`, `Client.search_text` und `Case.search_text` ([ADR-043](adr/043-suchraum-volltextsuche.md)) | [Auditor] [Dev] |

## D4. Privater Schmierzettel (#2935)

Unter „Mein Profil → Notizen“ kann eine Fachkraft je Konto und Einrichtung eine einzelne Seite fortlaufend bearbeiten. Nur dieses Konto kann den Inhalt in der Anwendung lesen und ändern. Der Text wird verschlüsselt gespeichert. Für die Fachdokumentation sind die vorgesehenen Akten zu verwenden. Bei Arbeitsnotizen bittet der Feldhinweis darum, Pseudonyme zu verwenden.

Der Aufbewahrungslauf löscht eine private Notiz endgültig, sobald die Frist ab der letzten Änderung überschritten ist. In „Verwaltung → Einstellungen → Datenschutz und Fristen“ kann die Einrichtung die Frist einstellen. Die Vorgabe beträgt 90 Tage. Wer den Text leert und speichert, löscht die Notiz sofort. Beim Löschen des Kontos oder der Einrichtung wird die Notiz ebenfalls gelöscht. Bei Auskunftsersuchen prüft der Träger einschlägige Inhalte außerhalb des automatischen Personen-Datenexports.

## E. Begriffe

Definitionen (PII, K-Anonymität, k-Anon-Retention, Pseudonymisierung, Legal Hold, Speicherbegrenzung, Soft-Delete-Strategien) → [glossar.md](glossar.md).
