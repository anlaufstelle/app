# ADR-053: Paketformat v2 und Paketweg in der Oberfläche

- **Status:** Proposed
- **Date:** 2026-11-22
- **Deciders:** Tobias Nix für die bestätigten Entscheide in #2827
- **Refs:** #2827, #2828

## Context

Format v1 überträgt Feldvorlagen und Dokumentationstypen. `manage.py load_package` lädt die Paketdatei über die Admin-Datenbankrolle. Der Lader gleicht Konfiguration in einer Transaktion anhand der Slugs innerhalb der Einrichtung ab. Sein Trockenlauf verwendet denselben Pfad und rollt die Änderungen zurück. Bei der Einrichtungserstellung verwendet der Systembereich den Lader bereits im Webrequest mit Super-Admin-Kontext. Ein Paketexport und ein Importpfad für Anwendungsbetreuungen fehlen. [ADR-037](037-konfigurationspakete-dynamische-felder.md)

## Decision

Die Entscheide stammen aus #2827. E-1 bis E-4, E-6 und E-7 sind bestätigt. E-5 war bei der Abfassung offen und ist seit dem 2026-12-03 entschieden (Nachtrag 2026-12-09 am Ende). Der Status dieses ADRs bleibt bis zu seiner Freigabe `Proposed`.

| Nr. | Entscheid |
| --- | --- |
| **E-1** | Anwendungsbetreuungen können Pakete in der Oberfläche exportieren und importieren. Der Import erfordert eine Vorschau und wird auditiert. `export_package` bietet den Export zusätzlich als Kommando an. |
| **E-2** | v2 ergänzt den Paketkopf, `is_active`, `description`, `retention_days`, Schnellvorlagen und Zeitfenster. Eine Aufbewahrungsfrist wird nur ausdrücklich bestätigt übernommen. Einrichtungseinstellungen gehören nicht ins Paket. |
| **E-3** | Ein Dokumentationstyp wird über den Paketpfad kopiert. Der Export liefert die Vorlage, der Umbenennen-Baustein vergibt Name und Slugs neu und schreibt Verweise im Paket um. Anschließend lädt derselbe Dienst das Paket. „Neu aus Kopie“ für eine Feldvorlage öffnet ein vorbelegtes Anlegeformular. |
| **E-4** | Eigener Meilenstein 0.99.16 nach Zeitbudget 0.99.15 und vor BYOAI. Die vorgezogenen Meilensteine 0.99.12 und 0.99.13 müssen für den Start dieses Meilensteins integriert sein. |
| **E-5** | „Behalten“, „Als Kopie anlegen“ und „Angleichen“ werden angeboten. Bei der Abfassung war die endgültige Vorauswahl offen und „Behalten“ vorläufig über eine austauschbare Konstante vorausgewählt. **Seit dem 2026-12-03 ist „Behalten“ als Vorauswahl entschieden** (Nachtrag 2026-12-09). Die Entscheidung im Einzelfall fällt anhand der Vorschau. |
| **E-6** | Eine Kopie eines Dokumentationstyps entsteht inaktiv. Sie übernimmt Systemtyp, Berichtszuordnung, Strichliste und Aufbewahrungsfrist. Für die Fristübernahme gilt die ausdrückliche Bestätigung aus E-2. |
| **E-7** | Aus dem Katalog lassen sich ganze Pakete oder einzelne Typen und Feldvorlagen übernehmen. Ein Import bietet vor dem Schreiben eine Sicherung und den Modus „Als Kopie anlegen“. Schnellvorlagen und Zeitfenster lassen sich in der Oberfläche pflegen. |

### Vorgeschlagene Setzungen

Die Vorschläge 1 bis 13 sind in #2827 als unbestätigt ausgewiesen.

| Nr. | Vorschlag |
| --- | --- |
| **Vorschlag 1** | Der Meilenstein heißt „Konfigurationspakete - 0.99.16“. |
| **Vorschlag 2** | Der gewählte Umgang mit vorhandenen Objekten gilt für den gesamten Import. |
| **Vorschlag 3** | Export, Upload und Katalog bieten dieselbe Auswahl einzelner Typen und Feldvorlagen. Ein ausgewählter Typ zieht seine Feldvorlagen mit. |
| **Vorschlag 4** | Zeitfenster werden über `label` identifiziert, Schnellvorlagen über Typ-Slug und Namen. Die Identität braucht keine Migration. Mehrdeutige Treffer sind Fehler. |
| **Vorschlag 5** | Der Import erfordert Sudo, der Export nicht. |
| **Vorschlag 6** | `CONFIG_IMPORT` und `CONFIG_EXPORT` protokollieren Prüfsummen und Zähler. Eine Typkopie verwendet `CONFIG_CREATE` mit `operation: copy`. Namen und Freitext aus dem Paket gehören nicht ins AuditLog. |
| **Vorschlag 7** | Der Lader liest v1 und v2, der Export schreibt v2. Der v1-Schlüsselsatz wird auf dem Stand nach #2804 eingefroren. Neue Schlüssel sind in einem v1-Paket ein Fehler. Der Paketkopf dient der Information. Er wird weder als Identität genutzt noch in der Einrichtung gespeichert. |
| **Vorschlag 8** | 512 KiB je Uploaddatei, eine Obergrenze für die Objektzahl und keine YAML-Aliase im Request. Die Vorschau zählt von einer Sensibilitätsänderung betroffene Datensätze. Oberhalb der Schwelle verweist sie auf die Kommandozeile. Die Objektgrenze und die Schwelle sind noch festzulegen. |
| **Vorschlag 9** | Das vorbelegte Formular „Neu aus Kopie“ für Feldvorlagen füllt die Berichtszuordnung nicht vor. |
| **Vorschlag 10** | Der Export schließt Vorbelegungen der Schnellvorlagen ein, weist darauf hin und bietet an, sie abzuwählen. |
| **Vorschlag 11** | Der Lader löscht keine Objekte und gleicht einen Bestand nicht durch Entfernen von Objekten ab. |
| **Vorschlag 12** | Bestehende Issues zusammenführen und mit den Nachfolgetickets verknüpfen. Der Vorschlag ist noch nicht ausgeführt. Die genaue Zuordnung steht in #2827. |
| **Vorschlag 13** | Im Modus „Als Kopie anlegen“ entstehen kopierte Dokumentationstypen inaktiv. Neue Typen ohne Slug-Treffer übernehmen `is_active` aus dem Paket. |

### Format und Ausführung

- Der v2-Paketkopf steht unter `package`. Die neuen Abschnitte heißen `time_filters` und `quick_templates`. Bei den neuen dreiwertigen Feldern lässt ein fehlender Schlüssel den Stand unverändert. Ein vorhandener Wert wird angewendet. `retention_days: null` entfernt die Typfrist bei ausdrücklicher Bestätigung. Ohne Bestätigung behält der Bestand seine Frist, bei einer Neuanlage bleibt sie leer. Schema #2830 · Lader #2831
- Upload, Katalog und Dokumentationstyp-Kopie verwenden die Auswahl, den Trockenlauf und den Lader. Der Bestätigungsschritt verwendet den geprüften Paketstand. Die Anwendung schreibt atomar. Der Kopierbaustein stellt neue Slugs unter der Sperre sicher und schreibt Feldreferenzen, Bedingungen und Schnellvorlagen um. Im Kopiermodus bricht ein `updated` den Vorgang ab. Abweichungen zwischen Vorschau und tatsächlichem Bestätigungsstand verlangen eine erneute Vorschau. #2836 · #2839
- Der Webdienst arbeitet unter der App-Datenbankrolle mit `NOBYPASSRLS`. Die Zieleinrichtung stammt allein aus dem Request mit `app.current_facility_id`. Alle Abfragen und Schreibzugriffe filtern ausdrücklich auf diese Einrichtung, auch wenn der Super-Admin-Kontext RLS umgeht. Das Kommando behält die Admin-Datenbankrolle und verwendet denselben Dienstkern. #2835 · [Migration 0085](../../src/core/migrations/0085_rls_superadmin_bypass.py) · [Migration 0091](../../src/core/migrations/0091_rls_superadmin_bypass_followup.py)

| Umgang mit gleichem Slug | Wirkung |
| --- | --- |
| **Behalten** | Vorhandenes bleibt bestehen. Neue Typen können passende vorhandene Feldvorlagen verwenden. Unvereinbare Bedingungen erscheinen als Vorschaufehler. |
| **Als Kopie anlegen** | Abweichendes erhält einen neuen Slug und Namen, etwa `slug-2` und „Name (Kopie)“. Ein wiederholter Import kann weitere Kopien anlegen. |
| **Angleichen** | Das Paket übernimmt für vorhandene Objekte die aufgeführten Werte unter Beachtung der unveränderlichen Eigenschaften und der Fristbestätigung. Dieser Modus dient auch zum Einspielen einer zuvor exportierten Sicherung. |

Inhaltlich gleiche Objekte werden in jedem Modus wiederverwendet und als unverändert gemeldet.

### Offene Punkte

- **Audit bei `load_package` ohne Nutzer — entschieden.** Der CLI-Lauf geht über denselben Importdienst wie die Oberfläche und schreibt je echtem Lauf einen `CONFIG_IMPORT` ohne Benutzer, gekennzeichnet mit `command: load_package` (Muster `export_facility`, `setup_facility`). #2835
- **Audit bei fehlgeschlagenen Importen — entschieden.** Nach dem Rollback steht ein Eintrag `operation: rejected` mit Prüfsumme und den bis dahin bekannten Zählern, auch bei einem unerwarteten Fehler im Dienst, auf der Importseite wie auf der Kommandozeile; ein erfolgreicher Import wird nie ausgewiesen. Abbrüche vor dem Dienst, Trockenläufe und ein Abbruch mit Strg-C (`BaseException`, alles zurückgerollt) schreiben keinen Eintrag. #2835
- **`load_package --default` im Bestand.** Offen bleibt, ob der explizite CLI-Aufruf bestehende Zeitfenster und Schnellvorlagen angleicht. Der Vorschlag für den Katalogumbau ist, den Abgleich auszuführen und im Bericht zu zeigen. Der Einrichtungs-Bootstrap legt diese Einträge weiterhin nur an, wenn der jeweilige Bestand leer ist. #2833

## Consequences

Bestehende v1-Pakete bleiben ladbar. Neue Exporte sind v2-Pakete. Eine Sicherung erfasst die Paketkonfiguration vor dem Import. Weil der Lader keine Objekte löscht, entfernt das spätere Einspielen der Sicherung keine beim Import neu angelegten Objekte. Der Formatumfang umfasst weder Einrichtungseinstellungen (`settings_overrides`) noch Träger-Vorlagen oder Fachdatensätze.

Der Schreibpfad muss als Webrequest und als Kommando mit getrennten Datenbankrollen geprüft werden. Trockenlauf, Fehler und zwischenzeitliche Änderungen dürfen keinen teilweise angewendeten Stand hinterlassen. Änderungen an Hausverbot-Typen müssen die Bann-Revision aktualisieren. Betroffene Bestandsdaten können bei großen Sensibilitätsänderungen einen CLI-Lauf erfordern. #2831 · #2835

## Alternatives considered

- **Eigener ORM-Kopierdienst.** Verworfen, weil er neben dem Paketlader einen zweiten Schreibpfad mit eigener Validierung und Konfliktbehandlung schaffen würde. #1856
- **Importauftrag mit privilegiertem Worker.** Verworfen, weil der Lader im einrichtungsgeschützten App-Request mit den bestehenden Berechtigungen laufen kann. #1814
- **Kompletter Umstieg auf v2.** Verworfen, weil bestehende v1-Pakete dadurch unladbar würden.

## References

- [ADR-037: Konfigurationspakete und entitätsübergreifende dynamische Felder](037-konfigurationspakete-dynamische-felder.md)
- [ADR-033: Runtime-Datenbankrolle](033-runtime-owner-role-separation.md)
- [Schema](../../src/core/packages/schema.py) · [Lader](../../src/core/packages/loader.py) · [Kommando](../../src/core/management/commands/load_package.py)
- Formatvorschlag #2141 · Request-Dienst #1882

## Nachtrag 2026-12-09: E-5 entschieden, Vorauswahl „Behalten“ (#2827)

Der Maintainer hat E-5 am 2026-12-03 in #2827 entschieden: Die Vorauswahl beim Import bleibt „Behalten“, alle drei Wege bleiben wählbar. Nur „Behalten“ verändert bei einem wiederholten Import nichts, und die Vorschau zeigt vor der Übernahme, was nicht ankommt. Der Code steht so: `DEFAULT_PACKAGE_IMPORT_MODE = "keep"` in [`forms/packages.py`](../../src/core/forms/packages.py). Die Sätze zu E-5 im Abschnitt Decision beschreiben den Stand bei der Abfassung. Die Vorschläge 1 bis 13 bleiben unbestätigt, der Status bleibt deshalb `Proposed`.

## Nachtrag 2026-12-09: Abgewählte Vorbelegungen lassen den Bestand stehen (#3232)

Der Maintainer hat am 2026-12-09 bestätigt, wie das Häkchen „Vorbelegte Werte mitnehmen“ wirkt. Ist es beim Export abgewählt, lässt der Export den Schlüssel `prefilled_data` bei jeder Schnellvorlage weg ([`export.py`](../../src/core/services/packages/export.py)). Ist es beim Import abgewählt, entfernt der Import den Schlüssel vor dem Laden aus dem Paket ([`import_preview.py`](../../src/core/services/packages/import_preview.py)). Ein fehlender Schlüssel heißt „Bestand behalten“ (`KEY_MISSING` in [`schema.py`](../../src/core/packages/schema.py), Lader [`loader.py`](../../src/core/packages/loader.py)): Vorhandene Vorbelegungen gleichnamiger Schnellvorlagen bleiben auch beim Angleichen stehen, neu angelegte Schnellvorlagen starten ohne Vorbelegung. Ein ausdrückliches `prefilled_data: {}` leert die Vorbelegungen weiterhin.

Das präzisiert Vorschlag 10 und die Regel für dreiwertige Felder unter „Format und Ausführung“ für Schnellvorlagen. Vor dieser Festlegung schrieb der Export ohne Häkchen ein leeres `{}`, und ein beim Import abgewähltes Häkchen leerte beim Angleichen die Vorbelegungen vorhandener Schnellvorlagen.

## Nachtrag 2026-12-10: Feste Vorbelegungen reisen als `core_values` mit (#3232)

Der Maintainer hat am 2026-12-09 entschieden #3232, dass Titel, Art, Priorität und Kontaktstufe einer Schnellvorlage im Paket und bei der Kopie eines Dokumentationstyps mitreisen, als optionaler Eintrag. Der Eintrag heißt `core_values` und steht je Schnellvorlage neben `prefilled_data` ([`schema.py`](../../src/core/packages/schema.py)). Das Format bleibt `schema_version: 2`; Pakete ohne den Eintrag bleiben gültig.

- **Drei Zustände wie bei `prefilled_data`.** Fehlt der Schlüssel, bleiben gespeicherte feste Angaben stehen. `{}` leert sie. Ein Wert ersetzt sie. Beide Einträge wirken unabhängig voneinander ([`loader.py`](../../src/core/packages/loader.py)).
- **Prüfung in zwei Stufen.** Das Schema prüft die vier Schlüssel und Textwerte. Der Lader prüft gegen den Zieltyp (Typart, Sensibilität, Auswahlwerte, Länge), verwirft Unzulässiges und meldet es als Warnung.
- **Export.** Mit **Vorbelegte Werte mitnehmen** steht der Eintrag bei jedem Typ, der feste Angaben kennt, auch leer. So entfernt das Einspielen der Sicherung Angaben wieder, die ein Import an vorhandenen Schnellvorlagen ergänzt hat. Typen ohne feste Angaben erhalten den Schlüssel nicht. Ohne das Häkchen fehlt er wie `prefilled_data`, beim Import wirkt die Abwahl ebenso ([`export.py`](../../src/core/services/packages/export.py), [`import_preview.py`](../../src/core/services/packages/import_preview.py)).

Ein Programmstand ohne diesen Nachtrag weist ein Paket mit `core_values` als unbekannten Schlüssel ab. Das ist die Folge der strikten Prüfung und betrifft nur den Weg von einem neueren zu einem älteren Stand.

Die Eindeutigkeit des Namens je Einrichtung und Typ braucht weiterhin keine Migration (Vorschlag 4): Das Modell prüft sie beim Speichern unter der exklusiven Konfigurationssperre ([`quick_template.py`](../../src/core/models/quick_template.py)), also auch für die technische Verwaltung und für gleichzeitige Schreiber. Direkte Massenschreibzugriffe wie `QuerySet.update` umgehen diese Prüfung.
