# Konfigurationspakete (Schema v1 und v2)

Ein **Konfigurationspaket** ist eine YAML-Datei, die Feldvorlagen, Dokumentationstypen, Feldgruppen, Feldzuordnungen und Feldbedingungen einer Einrichtung beschreibt. Pakete machen Formular-Konfiguration teilbar: Sie lassen sich versionieren, reviewen, zwischen Trägern austauschen und **idempotent** einspielen — ein zweiter Lauf gegen denselben Stand ändert nichts.

Der mitgelieferte Standardkatalog ist selbst ein Paket: [`src/core/packages/default.yaml`](../src/core/packages/default.yaml). Jeder `make seed`-Lauf spielt ihn über denselben Loader ein, den auch `manage.py load_package` benutzt.

- **Warum das Format so aussieht, wie es aussieht:** [ADR-037](adr/037-konfigurationspakete-dynamische-felder.md).
- **Warum `sort_order` zwei Bedeutungen hat:** [ADR-036](adr/036-globale-block-sequenz-feldordnung.md).
- **Welche Operatoren zu welchem Feldtyp passen:** [ADR-035](adr/035-evaluator-semantik-bedingte-feldlogik.md).

> **Der Objekt-Slug ist die Identität.** Der Loader findet Dokumentationstypen, Feldvorlagen und Feldgruppen ausschließlich über ihren Slug. Ein geänderter Objekt-Slug legt in **jeder** Einrichtung, die das Objekt schon trägt, ein Duplikat an, statt das vorhandene Objekt zu aktualisieren. Diese Objekt-Slugs sind nach dem Anlegen in Modell **und** Datenbank-Trigger unveränderlich — es gibt kein „Umbenennen" auf Objekt-Slug-Ebene.

---

## Mitgelieferter Katalog

Mitgelieferte Pakete liegen flach unter `core/packages/<name>.yaml`. Der technische Name wird bei `setup_facility --package <name>` und `load_package --package <name>` verwendet.

| Name | Domäne | Typen | Besonderheiten | Doku |
|---|---|---:|---|---|
| `default` | Niedrigschwellige Hilfe | 13 | Drei Standardschichten und zwei Schnellvorlagen am Typ „Kontakt“ | [Standardkatalog und Paketstruktur](#1-aufbau) |
| `beratungsstelle` | Offene Sprechstunde / Sozialberatung | 12 | Anonyme Kurzberatung, Beratungsgespräch ab Pseudonym, deaktivierbares Hausverbot | [Beratungsstelle-Paket](packages-beratungsstelle.md) |
| `awareness` | Awareness-Teams bei Veranstaltungen | 11 | Anonyme Kurzkontakte, sensibles Vorfallsprofil, kein Datei-Feld | [Awareness-Paket](packages-awareness.md) |
| `frauenhaus` | Schutzwohnung / Gewalt-Fachberatung | 12 | Pseudonyme Dokumentation, hochsensible Gefährdungslage, Schutzmaßnahmen ohne Hausverbotslogik | [Frauenhaus-Paket](packages-frauenhaus.md) |
| `jugendarbeit` | Mobile und offene Jugendarbeit | 12 | Anonyme Strichlisten, Gruppenangebote und U18-orientierte Fallarbeit | [Jugendarbeit-Paket](packages-jugendarbeit.md) |

Domänen-Pakete: siehe die Zeilen, die die jeweiligen Paket-Issues ergänzen (#2145 Beratungsstelle, #2137 Awareness, #2138 Frauenhaus, #2139 Jugendarbeit).

---

## Standardtypen für Personen, Fälle, Episoden und Aufgaben

Alle fünf Pakete liefern zusätzlich zu ihren Ereignistypen je einen Typ für `client`, `case`, `episode` und `workitem`. Die Typstufe ist jeweils `normal`; die Feldstufen bestimmen die wirksame Sichtbarkeit mit.

| Entität | Standardfeld | Feldstufe | Verschlüsselt | Assistenz liest |
|---|---|---|---|---|
| Person | `client-notes` | `elevated` | ja | nein |
| Fall | `standard-description` | `elevated` | ja | nein |
| Episode | `standard-description` | `elevated` | ja | nein |
| Aufgabe | `workitem-details` | `normal` | ja | ja |

Die Verschlüsselungszusage gilt nur bei aktivierter Feldverschlüsselung. `load_package --package <name>` lädt die Standardtypen mit; bei einem einzigen aktiven Typ wird er vorgewählt, bei mehreren ist die Auswahl erforderlich. Ohne Typ gibt es kein Detail-Freitextfeld. Typwechsel mit befüllten, wegfallenden Feldern erfordern eine Verlustbestätigung; sind Ursprungswerte für die handelnde Person unsichtbar, wird der Wechsel abgewiesen. Offline-Aufgaben werden ohne Detailfeld erfasst, Details werden online ergänzt. Pseudonyme und Titel bleiben unverschlüsselt: kurz halten, keine Klarnamen und keine Angaben nach Art. 9 DSGVO. Die mitgelieferten Pakete verwenden Schema v2. Der getrennte [Facility-Export](facility-export-schema.md) hat seine eigene Schemaversion.

## 1. Aufbau

Ein Paket verwendet die folgenden Schlüssel auf oberster Ebene.

| Schlüssel | Pflicht | Bedeutung |
|---|---|---|
| `schema_version` | **ja** | `1` für das ältere Format, `2` für die vollständigen Konfigurationspakete. |
| `field_templates` | nein | Feldvorlagen der Einrichtung (facility-weit, wiederverwendbar über mehrere Typen). |
| `document_types` | nein | Dokumentationstypen mit ihren Gruppen, Feldzuordnungen und Bedingungen. |
| `package` | nein, ab v2 | Paketkopf mit Metadaten wie Name und Herkunft. |
| `time_filters` | nein, ab v2 | Zeitfenster mit Bezeichnung und Uhrzeiten. |
| `quick_templates` | nein, ab v2 | Schnellvorlagen für deklarierte Typen. |

Unbekannte Schlüssel sind auf **jeder** Ebene ein Fehler — ein Tippfehler wie `sort_oder` soll auffallen, statt still zu verpuffen.

Der YAML-Lader erwartet UTF-8 und begrenzt Dateien auf 512 KiB,
20 Ebenen und 50.000 YAML-Knoten. Er weist doppelte Schlüssel und
YAML-Aliase ab. Vorbelegungen müssen sich unverändert als JSON speichern
lassen. Übergabefähige Pakete können im Kopf `name`, `description`,
`origin`, `app_version` und `exported_at` führen.

### Vollständiges Beispiel

Illustratives Beispiel im Format von [`default.yaml`](../src/core/packages/default.yaml) — kein wörtlicher Auszug: Werte und Umfang weichen vom Standardkatalog ab. Es zeigt jeden Formularbestandteil mindestens einmal.

```yaml
schema_version: 1

field_templates:
  # Eine Vorlage, die mehrere Dokumentationstypen teilen — genau einmal
  # deklariert, mehrfach per field_refs referenziert.
  - slug: dauer
    name: Dauer
    field_type: number
    min_value: 0          # optional; nur bei field_type: number
    max_value: 480         # optional; darf nicht unter min_value liegen
    stopwatch_enabled: true  # optional; nur bei field_type: number
    is_encrypted: false
    sensitivity: ""
    help_text: Dauer in Minuten

  - slug: alterscluster
    name: Altersgruppe
    field_type: select
    is_encrypted: false
    sensitivity: ""
    help_text: Geschätztes Alter
    # PFLICHT bei select/multi_select: Weglassen LEERT die Optionsliste.
    options:
      - {slug: u18, label: "U18", is_active: true}
      - {slug: "18-26", label: "18-26", is_active: true}
      - {slug: "27-plus", label: "27+", is_active: true}
      # Nicht löschen, sondern deaktivieren: bereits erfasste Werte behalten
      # ihr Label, neue Einträge können die Option nicht mehr wählen.
      - {slug: unbekannt, label: Unbekannt, is_active: false}

  - slug: notiz-krise
    name: Notiz (Krise)
    field_type: textarea
    is_encrypted: true
    sensitivity: high        # high erzwingt is_encrypted: true

  - slug: strassenkontakt
    name: Straßenkontakt
    field_type: boolean
    is_encrypted: false
    sensitivity: ""

  - slug: anhang
    name: Anhang
    field_type: file         # an event, client und case zulässig
    is_required: false
    is_encrypted: true       # bei file modellseitig erzwungen
    sensitivity: ""

document_types:
  - slug: kontakt            # Lookup-Key — muss exakt stimmen
    name: Kontakt
    entity_type: event       # event | client | case | episode | workitem — unveränderlich
    tally_enabled: true      # explizites Opt-in für die Strichliste
    # system_type: crisis    # nur ban | crisis, nur bei entity_type: event;
    #                        # wo einer existiert, immer mitführen
    report_key: contact      # Berichtszuordnung; leer→gesetzt ok, gesetzt→anders nicht
    sensitivity: normal
    icon: users
    color: indigo
    sort_order: 0            # Position des Typs in der Typ-Liste
    groups:
      # sort_order = Position des Gruppen-Blocks in der globalen Block-Sequenz
      - {slug: basisdaten, name: Basisdaten, sort_order: 0, is_collapsible: false}
      - {slug: leistungen-notizen, name: "Leistungen & Notizen", sort_order: 1, is_collapsible: true}
    field_refs:
      # MIT group_slug: sort_order = Innen-Index in der Gruppe (0..n-1)
      - {template_slug: dauer, group_slug: basisdaten, sort_order: 0}
      - {template_slug: alterscluster, group_slug: basisdaten, sort_order: 1}
      - {template_slug: notiz-krise, group_slug: leistungen-notizen, sort_order: 0}
      - {template_slug: anhang, group_slug: leistungen-notizen, sort_order: 1}
      # OHNE group_slug: sort_order = eigene Position in der globalen
      # Block-Sequenz — dieses freie Feld steht NACH beiden Gruppen (0, 1).
      - {template_slug: strassenkontakt, sort_order: 2}
    conditions:
      # Zeige „notiz-krise", wenn „dauer" größer als 10 ist.
      - {target: notiz-krise, depends_on: dauer, operator: greater_than, value: 10, group_index: 0}

  # Ein Typ ohne groups: alle Felder sind freie Blöcke und tragen ihre
  # Position in der globalen Block-Sequenz direkt.
  - slug: aufnahmebogen
    name: Aufnahmebogen
    entity_type: client      # Zusatzfelder an der Person
    sensitivity: normal
    sort_order: 0
    field_refs:
      - {template_slug: alterscluster, sort_order: 0}
      # Datei-Felder an Person und Fall (ADR-039). Bewusst
      # auskommentiert: der Standardkatalog liefert KEIN file-Feld an einer
      # Personen-/Fall-Vorlage aus — ob eine Einrichtung Dokumente an der Person
      # ablegt, ist eine Trägerentscheidung, kein Auslieferungs-Default.
      # Zum Aktivieren die Zeile einkommentieren; die Vorlage `anhang` ist oben
      # bereits deklariert und wird hier nur ein zweites Mal referenziert.
      # - {template_slug: anhang, sort_order: 1}
```

---

## 2. Feld-Referenz

Der Parser erkennt auch `schema_version: 2`. Der optionale Paketkopf
`package` enthält die Textfelder `name`, `description`, `origin`,
`app_version` und `exported_at` im ISO-8601-Format. Er beschreibt das Paket.

In v2 kann eine Feldvorlage `is_active` mitführen. Ein Dokumentationstyp
kann zusätzlich `is_active`, `description` und `retention_days` enthalten.
Eine fehlende Angabe lässt den Bestandswert stehen. Für `retention_days`
bedeutet `null` keine eigene Frist. Eine gesetzte Frist ist eine ganze
Zahl ab 1. Der Lader führt abweichende Fristen als zurückgehaltene Änderungen
auf. Mit `load_package --apply-retention` übernehmen Sie die Fristen ausdrücklich.
Im Trockenlauf erscheinen die geplanten Unterschiede, und die Datenbank bleibt
unverändert. Der Anwendungsdienst kann vorhandene Typen samt Gruppen,
Feldzuordnungen und Bedingungen sowie vorhandene Feldvorlagen beibehalten.
Er meldet Abweichungen zwischen Bestand und Paket.

Pflicht sind nur **Identität** und Werte ohne sinnvollen Modell-Default. Alles andere darf fehlen und fällt dann auf den Default zurück — ein Minimal-Eintrag ist `{slug, name}`.

### `field_templates[]`

| Schlüssel | Typ | Default | Anmerkung |
|---|---|---|---|
| `slug` | Slug (`a-z`, `0-9`, `-`) | **Pflicht** | Lookup-Key, facility-weit eindeutig, unveränderlich. **Reservierte Slugs** (feste Formularfeld-Namen) sind ein Schema-Fehler — s. Hinweis unter der Tabelle |
| `name` | nicht-leerer String | **Pflicht** | Muss im Paket eindeutig sein (UI-Unterscheidbarkeit) |
| `field_type` | `text`, `textarea`, `number`, `date`, `time`, `boolean`, `select`, `multi_select`, `file` | `text` | **Unveränderlich** nach dem Anlegen |
| `min_value`, `max_value` | ganze Zahl, `null` oder Schlüssel weglassen | *(nicht anfassen)* | Nur bei `field_type: number`; `min_value` darf nicht größer als `max_value` sein. **Tri-State** (#1934), siehe Hinweis unter der Tabelle |
| `is_required` | Bool | `false` | Pflichtfeld im Formular |
| `is_encrypted` | Bool | `false` | **Unveränderlich**; bei `file` und `sensitivity: high` erzwungen |
| `stopwatch_enabled` | Bool oder Schlüssel weglassen | `false` bei Neuanlage | Nur bei `field_type: number`. Bietet beim Anlegen eines Kontakts eine Stoppuhr an, die die Dauer misst und in ganzen Minuten einträgt (#2783). Ohne Schlüssel gilt die gespeicherte Einstellung weiter; ein Paket mit dem Schlüssel setzt seinen Wert bei jedem Lauf. |
| `show_in_read_views` | Bool oder Schlüssel weglassen | `true` bei Neuanlage | Steuert die Anzeige in Details, Kontaktvorschauen und Offline-Leseansichten. Die Werte bleiben für Bearbeitung, Auskunft und Auswertungen verfügbar. Ohne Schlüssel gilt die gespeicherte Einstellung weiter. |
| `show_as_badge` | Bool oder Schlüssel weglassen | `false` bei Neuanlage | Zeigt Feldwerte in eingeblendeten Spalten der Personen-, Kontakt- und Falllisten als Badge. Ohne Schlüssel gilt die gespeicherte Einstellung weiter. |
| `is_searchable` | Bool oder Schlüssel weglassen | `true` bei Neuanlage | Berücksichtigt das Feld in der Freitextsuche. Durchsuchbar sind nur unverschlüsselte Werte mit wirksamer Sensibilität `normal`. Ohne Schlüssel gilt die gespeicherte Einstellung weiter. |
| `is_filterable` | Bool oder Schlüssel weglassen | `true` bei Neuanlage | Bietet das Feld als Filter an, unabhängig von Anzeige und Freitextsuche. Feldart, Aktivität, Verschlüsselung und Rollenrechte begrenzen die Filterbarkeit. Ohne Schlüssel gilt die gespeicherte Einstellung weiter. |
| `sensitivity` | `""`, `normal`, `elevated`, `high` | `""` | `""` = erbt vom Dokumentationstyp; `high` erfordert `is_encrypted: true` |
| `options` | Liste | *(leer)* | Nur bei `select`/`multi_select`. **Weglassen leert die Liste** |
| `help_text` | String | `""` | |
| `default_value` | String (bei Zahlenfeldern in Anführungszeichen, z. B. `"15"`), `null` oder Schlüssel weglassen | *(nicht anfassen)* | Vorbelegung im Formular **bei neuen Einträgen** (ein vorhandenes Ereignis ohne gespeicherten Wert bleibt beim Bearbeiten leer; die Detailformulare für Person, Fall, Episode und Aufgabe belegen beim Bearbeiten weiterhin vor, die mitgelieferten Pakete tragen dort aber keine Zahlen-Defaults). **Tri-State** wie `min_value`/`max_value`, siehe Hinweis unter der Tabelle; ein Wert **setzt bei jedem Lauf** und überschreibt auch einen in der Oberfläche geänderten Default. Bei Zahlenfeldern muss der Wert eine ganze Zahl innerhalb der Grenzen sein |
| `report_key` | Schlüssel (`a-z`, `0-9`, `_`) oder `null` | `null` | Berichtszuordnung der Feldvorlage (#1849). **Nicht** gegen eine Werteliste geprüft — s. Hinweis unter der Typ-Tabelle. `null`/weglassen = keine Angabe (Bestand bleibt unangetastet) |

`options[]`-Einträge: `slug` (Pflicht, Slug-Format, eindeutig je Vorlage), `label` (Pflicht, nicht leer), `is_active` (Bool, Default `true`).

> **Zahlenbereichsgrenzen `min_value`/`max_value` als Tri-State (#1934):** Fehlt der Schlüssel, bleibt eine bestehende Grenze **unangetastet** — dasselbe Muster wie `tally_enabled`. Ein explizites `null` löscht die Grenze bewusst, ein Zahlenwert setzt sie. Eine Neuanlage ohne Schlüssel nutzt den Modell-Default `null` (keine Grenze).
>
> **Vorher/Nachher — ein echter Semantikwechsel, kein Bugfix an undokumentiertem Verhalten:** Bis zu dieser Änderung führte die Rücksync-Tabelle unten `min_value`/`max_value` ausdrücklich als „wird zurückgesetzt": Ein erneuter Lauf zog eine weggelassene Grenze **absichtlich** auf `NULL` zurück, auch eine über die Konfigurationsoberfläche gepflegte. Das war zugesichertes, dokumentiertes Verhalten. Die neue Regel gilt trotzdem **sofort** für jedes bestehende v1-Paket, ohne `schema_version`-Sprung, weil der Effekt nachweislich nur in eine Richtung wirkt: Die neue Semantik löscht in **keinem** Fall mehr, als die alte gelöscht hätte — Weglassen löscht jetzt nie, wo es vorher immer löschte; ein explizites `null` löscht in beiden Fassungen unverändert. Wer die alte „bei jedem Lauf zurücksetzen"-Wirkung an einem Feld ausdrücklich weiter will, trägt `min_value: null`/`max_value: null` ein. `default.yaml` selbst zeigt den Praxis-Impact: `dauer`, `ausgabe` und `rueckgabe` führen mindestens eine der beiden Grenzen nicht mit — jeder Reseed einer bestehenden Einrichtung hätte dort eine per Konfigurationsoberfläche gesetzte Grenze bisher stillschweigend gelöscht.

> **`default_value` als Tri-State — derselbe Semantikwechsel, aus demselben Grund:** Bis zu dieser Änderung schrieb jeder Lauf den Wert des Pakets, bei fehlendem Schlüssel also den Modell-Default `""`, über einen in der Konfigurationsoberfläche gepflegten Default. Jetzt lässt Weglassen den Bestand unangetastet, `null` oder `""` löscht, ein Wert setzt — **auch gegen einen in der Oberfläche geänderten Default**. Das gilt sofort für jedes bestehende v1-Paket, ohne `schema_version`-Sprung, weil die Wirkung einseitig schützend ist: Weglassen löscht nie mehr, wo es vorher immer löschte. Ein explizites `null` ist neu zulässig und löscht bewusst (der Parser lehnte es für diesen Schlüssel bisher als Schemafehler ab). Die mitgelieferten Pakete führen jetzt Defaults für ihre Zahlenfelder (`dauer` = 15, `ausgabe`, `rueckgabe` und `teilnehmende` = 1); jeder liegt innerhalb der Grenzen seines Felds. **Folge:** Bestehende Einrichtungen erhalten die Defaults erst mit einem erneuten `load_package`-Lauf (es gibt keine Migration dafür). Ein erneutes Anwenden eines mitgelieferten Pakets setzt einen davon abweichenden Default (z. B. `dauer` = 30) auf den Paketwert zurück; `--dry-run` führt das als `aktualisiert` auf. Das passiert nur bei einem ausdrücklichen `load_package`-Lauf: Die Ersteinrichtung und `setup_facility` lassen eine Einrichtung mit vorhandenem Katalog unangetastet. Einen Schalter, der einzelne Felder vom Rücksync ausnimmt, gibt es nicht. Wer einen eigenen Default dauerhaft behalten will, wendet das Paket nicht erneut an oder lässt in einer eigenen Paketdatei (`load_package --file`) den Schlüssel `default_value` dieses Felds weg.
>
> **Default außerhalb der Grenzen ist ein Fehler, nie ein stiller Zustand:** Der Lauf prüft den wirksamen Zahlen-Default gegen die wirksamen Grenzen — also gegen die Paketgrenzen **und** gegen eine in der Einrichtung gepflegte Grenze, die das Paket nicht führt. Liegt der Default außerhalb, bricht der Lauf mit einer Meldung zur Feldvorlage ab (Alles-oder-nichts, auch im `--dry-run`). Auflösung: die Grenze in der Einrichtung anpassen oder den Default im Paket ändern.
>
> **Betreiber-Sichtbarkeit ohne Dauerwarnung:** Weglassen ist für die meisten Zahlenfelder der Normalfall (die meisten Vorlagen verwalten gar keine Grenze) — eine Warnung bei jedem fehlenden Schlüssel würde jeden gewöhnlichen Lauf zuspammen. Der Report listet stattdessen einen eigenen, bei jedem Lauf frisch berechneten Abschnitt „**Unangetastete Bestandswerte**", aber **nur**, wenn dadurch tatsächlich ein vorhandener Wert erhalten bleibt. Er unterscheidet damit „unverändert, weil der Schlüssel fehlt (Bestand bleibt: `min_value=5` bzw. `default_value='30'`)" von „unverändert, weil Paket- und Bestandswert gleich sind" (Letzteres bleibt ein normaler `unverändert`-Eintrag ohne eigene Zeile) — ohne dafür eine Warnung zu erzeugen. Der Abschnitt erscheint gleichermaßen im Echtlauf und im `--dry-run`.
>
> **Bereichsverschärfung ohne stillen Datenumbau (#1914):** `min_value` und `max_value` gelten für künftige Schreibvorgänge; eine Migration oder ein Paketlauf verändert keine bereits gespeicherten `data_json`-Werte. Vor dem Setzen oder Verschärfen einer Grenze daher mit der Admin-DB-Rolle `python src/manage.py inventory_number_ranges --facility <UUID-oder-Name>` ausführen. Das Inventar nennt nur Entitätsart, Dokumentationstyp, Feld-Slug und Anzahl — nie gespeicherte Werte — und schreibt nichts.

> **Datei-Felder an allen drei Entitäten (#1738, [ADR-039](adr/039-owner-generische-dateianhaenge.md)):** `field_type: file` ist an `entity_type: event`, `client` und `case` zulässig; ein `field_ref` auf ein Datei-Feld unter einem Personen- oder Fall-Typ ist kein Schema-Fehler. Anhänge hängen an Ereignis, Person oder Fall. Ein Beispiel steht (auskommentiert) im Paket oben unter `aufnahmebogen`.
>
> **Ein Paket mit `file` an einem Personen- oder Fall-Typ bleibt bei `schema_version: 1`.** Ein Anwendungsstand, der Datei-Felder nur an Ereignissen kennt, kann ein solches Paket **nicht** einspielen.

> **Reservierte Slugs (#1726):** Ein `slug`, der einen festen Formularfeld-Namen trifft, wird als **Schema-Fehler** abgelehnt — das dynamische Feld würde sonst nackt unter seinem Slug im selben `<form>` das gleichnamige feste Feld überschreiben (stiller Datenverlust). Betroffen sind u. a. `pseudonym`, `notes`, `client`, `title`, `description`, `case`, `document_type`, `lead_user`, `contact_stage`, `age_cluster`, `occurred_at`; die vollständige, an allen Schichten (Paket-Schema, Config-Formular, Modell) geteilte Liste steht als `_RESERVED_SLUGS` in `core/models/slug.py`. Dieselbe Regel gilt für das nachträgliche **Zuordnen** einer bestehenden Feldvorlage mit reserviertem Slug über die Config-UI.

### `document_types[]`

| Schlüssel | Typ | Default | Anmerkung |
|---|---|---|---|
| `slug` | Slug | **Pflicht** | Lookup-Key, facility-weit eindeutig, unveränderlich |
| `name` | nicht-leerer String | **Pflicht** | muss im Paket eindeutig sein |
| `entity_type` | `event`, `client`, `case`, `episode`, `workitem` | `event` | **Unveränderlich** nach dem Anlegen |
| `tally_enabled` | Bool oder Schlüssel weglassen | *(nicht anfassen)* | Explizites Opt-in für die Strichliste. `true`/`false` wird geschrieben; fehlt der Schlüssel, bleibt ein bestehender Konfigurationswert erhalten, bei einem neuen Typ gilt der Modell-Default `false` |
| `default_billable` | Bool oder Schlüssel weglassen | *(nicht anfassen)* | Vorgabe für neue Kontakte dieses Ereignistyps. Ohne Schlüssel bleibt die Einstellung am vorhandenen Typ erhalten. Bei einem neuen Typ gilt `false`. |
| `system_type` | `ban`, `crisis` oder `null` | `null` | Nur bei `entity_type: event`. **Unveränderlich**, Ausnahme `null → Wert`. Nur die beiden Werte mit App-Wirkung (#1850) |
| `sensitivity` | `normal`, `elevated`, `high` | `normal` | steuert Rollen-Sichtbarkeit |
| `min_contact_stage` | `identified`, `qualified` oder `null` | `null` | Mindest-Kontaktstufe der Person — **wirkt nur bei `entity_type: event`**. **Pflicht bei `system_type: ban`:** Fehlt die Stufe oder steht dort `null`, lehnt das Schema das Paket mit einem Fehler am Pfad `min_contact_stage` ab, denn ein Hausverbot nennt immer eine Person |
| `report_key` | Schlüssel (`a-z`, `0-9`, `_`) oder `null` | `null` | Berichtszuordnung des Typs (#1849). **Unveränderlich**, Ausnahme `null → Wert`; `null`/weglassen = keine Angabe |
| `icon`, `color` | String | `""` | Optionale Metadaten für Pakete und Exporte, derzeit ohne sichtbare Wirkung in der Anwendung |
| `sort_order` | Int | `0` | Position des Typs in der Typ-Auswahl |
| `groups` | Liste | *(leer)* | additiv — siehe unten |
| `field_refs` | Liste | *(leer)* | additiv — siehe unten |
| `conditions` | Liste **oder Schlüssel weglassen** | *(nicht anfassen)* | Tri-State, siehe § 3 |

> **Berichtsschlüssel `report_key` (#1849):** Der Wert wird **nicht** gegen eine Werteliste geprüft. Der Werteraum kommt aus den Deklarationen der Reporting-Backends (`docs/reporting-plugins.md`) und kann in einem Fremdpaket ein anderer sein; ein Parserfehler machte dort das **ganze** Paket unladbar, obwohl nur eine Zeile fremd ist. Geprüft wird nur das **Format** (`a-z`, `0-9`, `_`) — das fängt den Tippfehler, ohne die Konvention zu erzwingen. Ein Schlüssel, den kein Backend kennt, erscheint stattdessen im Vollständigkeitshinweis des Berichts (`unknown_report_keys`).
>
> **Ehemals gültige Werte werden normalisiert:** `report_key: note` und `report_key: ban` werden zu `excluded` (dem Sentinel „gehört ausdrücklich in keinen Bericht") — mit einer **Warnung** im Report, damit die Übersetzung nicht still passiert. Die sieben zählenden Werte (`contact`, `crisis`, `medical`, `needle_exchange`, `accompaniment`, `counseling`, `referral`) heißen als Berichtsschlüssel genauso und laufen unverändert durch.
>
> **Weglassen heißt „keine Angabe", nicht „entfernen":** anders als bei `system_type` ist ein fehlender `report_key` gegen einen gesetzten Bestandswert **kein** Fehler — jedes vor dieser Änderung veröffentlichte Paket bleibt gegen eine aktualisierte Instanz ladbar. Ein gesetzter Schlüssel lässt sich über das Paketformat nicht entfernen; das verbietet die Änderbarkeits-Regel ohnehin.
>
> **Zwei Ebenen, zwei Fragen.** `report_key` gibt es an beiden Objektarten, und sie beantworten Verschiedenes: Der Schlüssel am **Dokumentationstyp** entscheidet, **welche Ereignisse** ein Bericht zählt (er wirkt nur an Typen mit `entity_type: event`); der Schlüssel an der **Feldvorlage** entscheidet, **woher** ein Bericht seine Werte liest (Minuten, Stückzahlen, Auswahlwerte). Ein Bericht über Feldwerten braucht deshalb beides — einen Typ mit passendem Schlüssel **und** eine Feldvorlage mit dem Feld-Schlüssel, die per `field_refs` an genau diesem Typ hängt und dort aktiv ist; manche Berichte fordern mehrere davon am selben Typ (der Beispiel-Spritzentausch je eine für Ausgabe und Rückgabe).
>
> **Fehlt die Feldvorlage, entstehen keine Nullwerte — der Bericht verschwindet.** Trägt kein passender aktiver Typ sie, gilt der Bericht für diese Einrichtung als nicht verfügbar und wird gar nicht erst angeboten (ein Direktaufruf endet mit „nicht verfügbar"). Nur wenn sie an *einem* der gebundenen Typen fehlt, zählen dessen Ereignisse weiter mit, tragen aber nichts zur Summe bei — der Bericht weist das als Vollständigkeitshinweis aus.
>
> **`excluded` ist nicht dasselbe wie Weglassen.** Beides hält den Typ aus jedem Bericht heraus; nur `excluded` ist zugleich eine vollständige Aussage. Ein Typ **ohne** Schlüssel erscheint im Vollständigkeitshinweis der Berichte, die alle Ereignisse gegenrechnen („… Dokumentationstypen ohne Berichtszuordnung im Zeitraum") — ein Typ mit `excluded` nicht (#1819). Für Typen, die bewusst nie in einem Bericht auftauchen sollen, ist `excluded` deshalb der richtige Wert; `default.yaml` führt ihn an `notiz` und `hausverbot`. Aber mit Bedacht setzen: `excluded` zählt als **gesetzt** und ist danach unveränderlich (Tabellenzeile oben) — beim Empfänger eines Pakets bleibt dann nur Deaktivieren und Neuanlegen. Ausführlich: [admin-guide.md § 2.5](admin-guide.md#25-dokumentationstypen-konfigurieren).

> **Strichlisten-Opt-in `tally_enabled` (#1637, #1906):** Der Schlüssel akzeptiert nur die YAML-Wahrheitswerte `true` und `false`. Bei einem bestehenden Typ ist sein Fehlen absichtlich nicht gleichbedeutend mit `false`: Das Paket lässt ein in der Konfigurationsoberfläche gepflegtes Opt-in unverändert. Ein explizites `true` oder `false` synchronisiert den Wert dagegen zurück. Die Freigabe allein reicht nicht für die Anzeige: Die Strichliste nimmt nur aktive Ereignis-Typen ohne Mindest-Kontaktstufe; sie erfasst Zahlen, Einfachauswahl und Ja/Nein aus aktiven Pflichtfeldern ohne Bedingungen.

> **Entfallene `system_type`-Werte (#1850):** Die sieben reinen Berichtswerte (`contact`, `medical`, `needle_exchange`, `accompaniment`, `counseling`, `referral`, `note`) sind aus dem Enum entfernt. Ein Paket, das einen davon noch mitführt, **bleibt ladbar** — der Wert entfällt ersatzlos, mit einer **Warnung** im Report (dieselbe Linie wie bei `category`: kein Fehler, aber auch kein stiller Wegfall). Ein *unbekannter* Wert bleibt dagegen ein Fehler: Anders als beim `report_key` ist der Werteraum hier eine feste, eingefrorene Liste (RFC #1748) und kein Fremdvokabular. Die Berichtszuordnung, die die sieben Werte trugen, steht im `report_key`; beim Update hat sie eine Datenmigration übernommen. Empfehlung: beim nächsten Pflege-Durchgang aus dem Paket entfernen.

> **Ignorierter Schlüssel `category` (#1749, [ADR-040](adr/040-documenttype-category-entfernt.md)):** `DocumentType.category` gibt es nicht mehr. Pakete mit diesem Schlüssel bleiben in beiden Schemaversionen ladbar. Der Lader ignoriert den Wert und meldet jeden betroffenen Typ mit einer **Warnung** im Report („Diese Schlüssel gibt es im Datenmodell nicht mehr …“). Entfernen Sie den Schlüssel bei der nächsten Überarbeitung des Pakets.

### `groups[]` · `field_refs[]` · `conditions[]`

| Abschnitt | Schlüssel | Anmerkung |
|---|---|---|
| `groups[]` | `slug` (Pflicht), `name` (Pflicht), `sort_order` (Int, `0`), `is_collapsible` (Bool, `false`), `start_collapsed` (optionaler Bool) | Slug eindeutig **je Dokumentationstyp**. `start_collapsed: true` startet einklappbare Gruppen geschlossen. Fehlt der Schlüssel, behalten vorhandene Gruppen ihre Einstellung und neue Gruppen starten offen. |
| `field_refs[]` | `template_slug` (Pflicht), `group_slug` (Slug oder weglassen), `sort_order` (Int, `0`) | `template_slug` muss unter `field_templates` stehen, `group_slug` unter `groups` **desselben Typs**; jede Vorlage höchstens einmal je Typ |
| `conditions[]` | `target` (Pflicht), `depends_on` (Pflicht), `operator` (Pflicht), `value` (JSON-typisiert, Default `null`), `group_index` (Int ≥ 0, `0`) | `target`/`depends_on` sind **Feldvorlagen-Slugs** und müssen in den `field_refs` desselben Typs stehen; `target != depends_on` |

Operatoren: `equals`, `not_equals`, `contains`, `greater_than`, `less_than`, `is_empty`, `is_not_empty`. **Welche Kombination aus Operator und Quell-Feldtyp gültig ist, prüft nicht das Schema, sondern das Modell beim Laden** ([ADR-035](adr/035-evaluator-semantik-bedingte-feldlogik.md) enthält die Matrix). Solche Verstöße erscheinen als Loader-Fehler mit dem Bezeichner `<typ-slug>/<ziel><-<quelle>`, nicht als Schema-Pfadfehler. Innerhalb eines `group_index` gilt UND, über verschiedene `group_index` hinweg ODER.

### `time_filters[]` und `quick_templates[]` ab v2

Zeitfenster werden je Einrichtung über `label` zugeordnet. `start_time` und
`end_time` stehen als Text im Format `"HH:MM"`. Ein Ende vor dem Beginn
bezeichnet ein Zeitfenster über Mitternacht. Hat ein gespeichertes Zeitfenster
Sekunden, schreiben Export und Sicherung sie mit, etwa `"08:00:30"`. Gelesen
werden Sekunden nur in solchen Dateien, erkennbar an `origin: facility` im
Paketkopf; in jedem anderen Paket bleiben sie ein Fehler. Programmstände bis
v0.99.15 weisen eine Datei mit Sekunden ab.

Schnellvorlagen werden je Einrichtung über `document_type` (Typ-Slug) und
`name` zugeordnet; ein Name kommt je Typ nur einmal vor. Bestehen in der
Einrichtung schon gleichnamige Schnellvorlagen an einem Typ, brechen Export,
Typkopie und Importvorschau mit einer Meldung ab, die Name und Typ nennt und
auf **Verwaltung → Schnellvorlagen** zum Umbenennen verweist. Der Typ muss im
Paket stehen. `prefilled_data` verweist
auf dessen `field_refs`. Der optionale Eintrag `core_values` führt die festen
Formularangaben: `title`, `item_type`, `priority` und `contact_stage`, jeweils
als Text und nur, soweit der Typ die Angabe kennt (`title` bei Fall, Episode
und Aufgabe, `item_type` und `priority` bei Aufgabe, `contact_stage` bei
Person; keine davon ab Sensibilität **Erhöht**). Ein anderer Schlüssel ist ein
Fehler. Der Lader prüft beide Einträge gegen die tatsächlich
vorhandene Konfiguration und meldet jede ganz oder teilweise verworfene Angabe.
Für das folgende Beispiel setzen Sie oben `schema_version: 2` und hängen
die beiden Listen an das [vollständige Beispiel](#vollständiges-beispiel) an.

```yaml
time_filters:
  - {label: Nacht, start_time: "22:00", end_time: "08:00", is_active: true}
quick_templates:
  - {document_type: kontakt, name: Kontakt 30 Min, prefilled_data: {dauer: 30}}
```

An einem Aufgabentyp stehen die festen Angaben als eigenes Mapping am
Eintrag, etwa `core_values: {title: Rückruf vereinbaren, priority: important}`.

Beide Listen können `is_active` und `sort_order` mitführen. Bei fehlendem
Schlüssel gilt der bisherige Wert oder bei einer Neuanlage der Modell-Default.
Für `prefilled_data` und `core_values` gilt dasselbe, je Eintrag für sich:
Fehlt der Schlüssel, bleibt dieser Teil der Vorbelegung an einer vorhandenen
Schnellvorlage beim Angleichen unverändert, und eine neue Schnellvorlage
startet ohne ihn. `prefilled_data: {}` leert beim Angleichen die frei belegten
Felder, `core_values: {}` die festen Angaben. Mit **Behalten** und **Als Kopie
importieren** bleiben vorhandene Schnellvorlagen ohnehin unverändert; neu
angelegte Kopien erhalten beide Einträge. Der Export schreibt `core_values`
nur bei Typen, die feste Angaben kennen, dort auch leer. Ein Export ohne
**Vorbelegte Werte mitnehmen** lässt beide Schlüssel weg; beim Import wirkt das
abgewählte Häkchen ebenso. Pakete ohne `core_values` bleiben gültig. Ein
Programmstand, der den Eintrag nicht kennt, darunter v0.99.13, weist ein Paket
mit `core_values` als unbekannten Schlüssel ab.
Doppelte Kennungen im Paket oder eine mehrdeutige Zuordnung im Bestand führen
zum Abbruch des ganzen Laufs. Die Vorschau zeigt Unterschiede für beide
Objektarten. Der Modus `keep` bewahrt vorhandene Einträge.

### `sort_order` — eine Zahl, zwei Bedeutungen

Seit [ADR-036](adr/036-globale-block-sequenz-feldordnung.md) teilen sich Feldgruppen und ungruppierte Felder **eine** Sequenz je Dokumentationstyp. Ein **Block** ist entweder eine Gruppe oder ein einzelnes freies Feld:

| Ort | Bedeutung von `sort_order` |
|---|---|
| `groups[].sort_order` | Position des **Gruppen-Blocks** in der globalen Block-Sequenz |
| `field_refs[].sort_order` **ohne** `group_slug` | Position des **freien Feld-Blocks** in **derselben** globalen Sequenz |
| `field_refs[].sort_order` **mit** `group_slug` | Innen-Index (`0..n-1`) **innerhalb** der Gruppe |
| `document_types[].sort_order` | Position des Typs in der Typ-Auswahl (unabhängig davon) |

So entstehen Layouts wie `Feld_x · Gruppe_A(…) · Feld_a · Gruppe_B(…)`. Im Beispiel oben tragen `basisdaten` = 0, `leistungen-notizen` = 1 und `strassenkontakt` = 2 die drei Blockpositionen; `dauer` = 0 / `alterscluster` = 1 sind Innen-Indizes von `basisdaten`. Der Loader schreibt die Werte **1:1** — das Paket ist deklarativ, es wird nichts umnummeriert.

> **Blockpositionen müssen eindeutig sein (Schema-Fehler).** Weil der Loader die Werte 1:1 übernimmt, ist jede doppelt vergebene Position ein **Schema-Fehler**, nicht bloß eine Warnung (sonst wäre die Reihenfolge undefiniert und von der DB-Zeilenordnung abhängig). Konkret:
> - In der **globalen Block-Sequenz** eines Typs muss jede Position eindeutig sein — über Gruppen (`groups[].sort_order`) **und** ungruppierte Felder (`field_refs[].sort_order` **ohne** `group_slug`) hinweg. Zwei Gruppen auf `0`, oder eine Gruppe auf `0` und ein freies Feld auf `0`, sind ein Fehler.
> - **Innerhalb einer Gruppe** muss der Innen-Index (`field_refs[].sort_order` **mit** `group_slug`) je Gruppe eindeutig sein.
> - Beide Ebenen sind **unabhängig**: ein Innen-Index `0` darf gleich einer globalen Blockposition `0` sein, und derselbe Innen-Index in zwei verschiedenen Gruppen ist erlaubt.
>
> Achtung Default: `sort_order` fehlt ⇒ `0`. Mehrere freie Felder **ohne** `sort_order` landen damit alle auf Position `0` und kollidieren — freie Felder brauchen explizite, verschiedene Positionen.

---

## 3. Loader-Semantik

Der Loader gleicht Typen und Vorlagen anhand ihrer stabilen Kennungen ab. Er schreibt bei Abweichungen.
`load_package --default` gleicht auch Zeitfenster und Schnellvorlagen ab und führt sie im Bericht auf.
Mit `--dry-run` sehen Sie die geplanten Änderungen. Die Ersteinrichtung legt die Komfortobjekte nur an, wenn die entsprechende Liste leer ist.

### Report-Buckets

| Bucket | Bedeutung |
|---|---|
| `angelegt` (`created`) | Objekt existierte nicht und wurde neu angelegt |
| `aktualisiert` (`updated`) | Objekt existierte, mindestens ein Wert wich ab und wurde überschrieben |
| `unverändert` (`unchanged`) | Objekt existierte und stimmte in allen vom Paket abgedeckten Werten überein |
| `Warnungen` | Nicht-blockierende Hinweise: verschwindende Options-Slugs, ersetzte/entfernte Bedingungen |
| `Fehler` | Mindestens ein Objekt konnte nicht angewendet werden ⇒ **der gesamte Lauf rollt zurück** |

**Idempotenz-Probe:** Ein zweiter Lauf direkt nach einem erfolgreichen ersten muss in **jedem** Abschnitt `angelegt (0)` und `aktualisiert (0)` melden. Tut er das nicht, ist entweder das Paket oder der Loader fehlerhaft.

### Was der Loader anfasst — und was nicht

Der Dokumentationstyp „Notiz“ bleibt in den mitgelieferten Paketen für die
Kontaktdokumentation mit Freitext verfügbar. Neue Einrichtungen starten ohne
Notiz-Kachel in der Strichliste. Beim erneuten Import bleibt die vorhandene
Einstellung für die Kachel erhalten. Wer sie ändern möchte, kann das unter
Verwaltung → Dokumentationstypen → Notiz tun.

| Angabe im Paket | Wirkung |
|---|---|
| Wert steht drin | wird geschrieben (auch wenn er per UI geändert wurde — **Rücksync**) |
| Einzelwert ohne gesonderte Regel fehlt (z. B. `help_text`, `options`) | Der **Modell-Default** wird geschrieben. |
| `icon`, `color` oder `sort_order` am Typ fehlen | Die gespeicherte Einstellung des jeweiligen Schlüssels gilt weiter. |
| `tally_enabled` fehlt | Ausnahme: Am bestehenden Typ bleibt ein in der Konfigurationsoberfläche gepflegter Wert **unangetastet**; beim Anlegen gilt der Modell-Default `false` |
| `stopwatch_enabled` fehlt | Die bestehende Einstellung der Feldvorlage gilt weiter. Beim Anlegen gilt `false`. |
| `show_in_read_views`, `show_as_badge`, `is_searchable` oder `is_filterable` fehlen | Die gespeicherte Einstellung des jeweiligen Schlüssels gilt weiter. Neue Vorlagen verwenden die in der [Feld-Referenz](#field_templates) aufgeführten Standardwerte. |
| `min_value`/`max_value` fehlen (#1934) | Ausnahme, je Grenze einzeln: An der bestehenden Vorlage bleibt eine gepflegte Grenze **unangetastet**; `null` löscht sie bewusst; beim Anlegen gilt der Modell-Default `null` (keine Grenze) |
| `default_value` mit Wert | Wird geschrieben — auch wenn der Default per Oberfläche geändert wurde (**Rücksync**); `--dry-run` zeigt es als `aktualisiert` |
| `default_value` fehlt | Ausnahme: An der bestehenden Vorlage bleibt ein in der Konfigurationsoberfläche gepflegter Default **unangetastet**; `null` (oder `""`) löscht ihn bewusst; beim Anlegen gilt der Modell-Default `""` (keine Vorbelegung). Der Report führt den erhaltenen Wert unter „Unverändert, weil das Paket den Schlüssel nicht führt“ |
| `conditions`-Schlüssel fehlt | Bestehende Bedingungen bleiben **unangetastet** |
| `conditions: []` | Alle Bedingungen des Typs werden **gelöscht** |
| `conditions: [ … ]` | Wholesale-Replace; bei inhaltlicher Gleichheit passiert nichts (`unverändert`) |
| Gruppe/Feldzuordnung nicht (mehr) erwähnt | bleibt **stehen** — v1 ist additiv und entfernt nie |
| Schlüsseln aus Schema v2 in einem v1-Paket | Der Parser meldet einen Fehler mit dem Pfad des Schlüssels. |

### Unveränderliche Werte

Weicht einer dieser Werte vom Bestand ab, ist das ein **Fehler** — der Loader wechselt sie nie still:

| Objekt | Unveränderlich | Ausnahme |
|---|---|---|
| Feldvorlage | `slug`, `field_type`, `is_encrypted`, `report_key` | `report_key: null → Wert`; Schlüssel im Paket weglassen = keine Angabe |
| Dokumentationstyp | `slug`, `entity_type`, `system_type`, `report_key` | `system_type: null → Wert` (bestehende Typen ohne `system_type`); `report_key: null → Wert`, Weglassen = keine Angabe |
| Feldgruppe | `slug` | — |

`is_encrypted` wird **vor** dieser Prüfung nach oben normalisiert: `field_type: file` und `sensitivity: high` erzwingen `true` (wie im Modell). Ein Paket mit `field_type: file` ohne `is_encrypted: true` bleibt dadurch idempotent. Ein *explizites* `is_encrypted: false` an einem `file`-Feld ist dagegen ein Schema-Fehler.

### Alles-oder-nichts

Der ganze Lauf liegt in **einer** Transaktion. Fehler werden über den kompletten Lauf **gesammelt** (jeder mit Bezeichner) und am Ende gebündelt gemeldet; danach rollt alles zurück — auch die bis dahin erfolgreichen Objekte. Es gibt keinen halb angewendeten Zustand.

Bezeichner in Report und Fehlermeldungen:

| Objektart | Bezeichner |
|---|---|
| Feldvorlage, Dokumentationstyp | `<slug>` |
| Feldgruppe, Feldzuordnung | `<typ-slug>/<slug>` |
| Bedingung | `<typ-slug>/<ziel-slug><-<quell-slug>` |

Schema-Fehler (vor dem Laden) tragen stattdessen den **Pfad in der YAML**, z. B. `document_types[2].field_refs[0].template_slug`.

---

## 4. `manage.py load_package`

```
docker compose -f docker-compose.prod.yml run --rm maintenance \
  load_package (--file <pfad/zur/paket.yaml> | --package <name> | --default) --facility <uuid> [--apply-retention] [--dry-run]
```

| Argument | Pflicht | Bedeutung |
|---|---|---|
| `--file` | ja¹ | Pfad zur Paket-YAML |
| `--package` | ja¹ | Mitgeliefertes Paket aus dem Katalog nach technischem Namen |
| `--default` | ja¹ | Statt `--file`: der mitgelieferte Standardkatalog (`core/packages/default.yaml`) |
| `--facility` | ja | UUID der Ziel-Einrichtung (`Facility.id`) |
| `--apply-retention` | nein | Übernimmt `retention_days` aus dem Paket; ohne die Option meldet der Bericht abweichende Fristen als zurückgehalten |
| `--dry-run` | nein | Simuliert den Lauf und rollt am Ende zurück — **identischer Code-Pfad**, der Report zeigt exakt, was ein Echtlauf getan hätte |

¹ Genau eines von `--file` / `--package` / `--default`. Mehrere Quellen zusammen oder gar keine brechen mit einer Meldung ab. `--default` ist ein weiterhin unterstützter Alias für `--package default`.

> **`--default` — Standardkatalog nachziehen (#1883).** `manage.py setup_facility` stattet eine **neue** Einrichtung automatisch mit dem Standardkatalog aus — eine Einrichtung, die schon Dokumentationstypen oder Feldvorlagen trägt, lässt es dagegen unangetastet (Ersteinrichtung, kein Katalog-Update). Für eine **bestehende** Einrichtung — im Django-Admin unter **Core → Einrichtungen** entstanden, oder mit `--no-default-package` bewusst leer gestartet — ist `--default` der Weg dorthin: fachlich identisch zu `--file <container-pfad>/default.yaml`, nur ohne dass der Betreiber diesen Pfad kennen muss. Auf Bestandszeilen gilt dabei die übliche Rücksync-Semantik dieses Commands (siehe Tabelle unten) — deshalb erst mit `--dry-run`. Ohne mindestens einen Typ mit `entity_type: event` bleibt die Typ-Auswahl beim Dokumentieren leer.

> ⚠️ **Domänen-Pakete sind Ersatz, nicht Zusatz.** Ein mitgeliefertes Paket außer `default` wird nur auf eine frische, katalogfreie Einrichtung geladen. Trägt die Einrichtung Typ- oder Feld-Slugs, die im gewählten Paket nicht vorkommen, bricht der Command auch mit `--dry-run` ab und nennt die fremden Slugs. Das schützt insbesondere wiederverwendete Slugs und deren vollständig zurückgeschriebene Optionslisten. Für eine neue Einrichtung deshalb `setup_facility --package <name>` verwenden; der Doppellauf **desselben** Pakets bleibt idempotent erlaubt. Nur `--default` / `--package default` behält für bestehende Einrichtungen die dokumentierte Rücksync-Semantik.

Beispiele über den dedizierten **Maintenance-Service** (siehe Kasten):

```bash
docker compose -f docker-compose.prod.yml run --rm \
  -v "$PWD/paket.yaml:/tmp/paket.yaml:ro" maintenance \
  load_package --file /tmp/paket.yaml --facility <uuid> --dry-run

# Standardkatalog statt eigener Datei:
docker compose -f docker-compose.prod.yml run --rm maintenance \
  load_package --default --facility <uuid> --dry-run

# Mitgeliefertes Domänen-Paket — nur gegen eine frische Einrichtung:
docker compose -f docker-compose.prod.yml run --rm maintenance \
  load_package --package awareness --facility <uuid> --dry-run
```

> ⚠️ **Rollen-Voraussetzung.** Der Loader schreibt in sieben Tabellen mit Row-Level-Security (`core_documenttype`, `core_fieldtemplate`, `core_documenttypefield`, `core_fieldgroup`, `core_fieldcondition`, `core_timefilter`, `core_quicktemplate`). Die Laufzeit-Rolle des `web`-Containers ist `NOBYPASSRLS` und hat außerhalb eines Requests keinen Einrichtungs-Kontext — deshalb sieht `web` die Admin-Zugangsdaten gar nicht. Der opt-in Service `maintenance` laedt sie und verbindet als BYPASSRLS-Rolle; der Command prüft das vorab und bricht mit einer klaren Meldung ab. Hintergrund: [Ops-Runbook § 9.5](ops-runbook.md), [ADR-033](adr/033-runtime-owner-role-separation.md). Bei einer lokalen Entwicklungs-Datenbank, deren Rolle ohnehin Superuser ist, ist der Maintenance-Pfad überflüssig.

**Audit (#2835):** Der Command wendet das Paket über denselben Dienst an wie die Importseite unter **Verwaltung → Konfigurationspakete** und schreibt je echtem Lauf genau einen Audit-Eintrag `CONFIG_IMPORT` mit der SHA-256 der gelesenen Datei (bei `--package`/`--default` der mitgelieferten YAML samt Paketname), Zählern je Objektart, `on_existing: update` und `apply_retention`. Ein abgewiesener oder mit einem unerwarteten Fehler abgebrochener Lauf steht nach dem Rollback als `operation: rejected` im Protokoll, `--dry-run` schreibt keinen Eintrag. Ein Abbruch mit Strg-C rollt alles zurück und hinterlässt ebenfalls keinen Eintrag. Abbrüche vor dem Dienst (Paketquelle, YAML- oder Schemafehler, fremde Katalog-Slugs, fehlende Bypass-Rolle, unbekannte Einrichtung) schreiben keinen Eintrag: Sie lesen keine Konfiguration und ändern nichts. Weil keine Person handelt, trägt der Eintrag keinen Benutzer, dafür `command: load_package`. Die Grenzen der Oberfläche (500 Objekte, 1.000 neu zu prüfende Datensätze, Request-Zeitlimit) gelten für den Wartungslauf nicht.

**Exit-Verhalten:** `0` bei Erfolg. Ein Abbruch mit `CommandError` (Exit ≠ 0) bei fehlender oder doppelter Paketquelle, unlesbarer Datei, YAML-Syntaxfehler (dazu zählen **doppelte Schlüssel** in einem Mapping — siehe unten), fehlender/unbekannter Facility-UUID, Schema-Verstoß, Loader-Fehler oder wenn die Datenbank den Lauf wegen einer gleichzeitigen Änderung abbricht; dann den Befehl wiederholen. Bei Loader-Fehlern wird der (verworfene) Report **trotzdem** ausgegeben — er zeigt, was ohne die Fehler passiert wäre.

> **Doppelte YAML-Schlüssel sind ein Fehler.** Trägt ein Mapping denselben Schlüssel zweimal (z. B. versehentlich zwei `name:` oder zwei `sort_order:` in einem Eintrag), bricht der Import mit Key-Name und Zeile ab — statt still den letzten Wert zu übernehmen (Last-Write-Wins). Das gilt für Pakete **und** den Standardkatalog (`default.yaml`), die beide über denselben strikten Loader gelesen werden.

> **`--dry-run` kann fehlschlagen.** Ein Dry-Run mit Fehlern bricht genauso ab wie ein Echtlauf (Exit ≠ 0). Das ist der Sinn der Sache: erst prüfen, dann anwenden.

**Empfohlener Ablauf gegen eine bereits ausgestattete Einrichtung:**

1. `--dry-run` laufen lassen und den Report lesen — insbesondere den `aktualisiert`-Bucket und alle Warnungen.
2. Prüfen, ob die gemeldeten Aktualisierungen gewollt sind (siehe „Rücksync" unten).
3. Ohne `--dry-run` anwenden.
4. Denselben Befehl **erneut** ohne `--dry-run` laufen lassen: alles muss `unverändert` melden.

Beispiel-Ausgabe (gekürzt):

```
Feldvorlagen:
  angelegt (0): –
  aktualisiert (1): alterscluster
  unverändert (24): dauer, notiz, leistungen, …
Dokumentationstypen:
  angelegt (0): –
  aktualisiert (0): –
  unverändert (9): kontakt, krisengespraech, …

Warnungen (1):
  alterscluster: Diese Options-Slugs fehlen im Paket und verschwinden aus der Feldvorlage: unbekannt. …

Import abgeschlossen.
```

---

## Konfiguration exportieren

```sh
python src/manage.py export_package --facility <uuid-oder-name> --output konfiguration.yaml
```

Der Export umfasst die importierbaren Konfigurationsobjekte im Schema v2.
Er enthält keine Fall- oder Personendaten. Mit `--document-type <slug>` oder
`--field-template <slug>` wählen Sie einzelne Einträge aus. Ein Typ zieht
seine Feldvorlagen mit. Die Wissensdatenbank ist nicht Teil des Pakets:
Artikeltypen und ihre Kernfeldvorlagen (`artikel-titel`,
`artikel-kategorie`, `artikel-inhalt`) fehlen im Export und in der Auswahl.
Ein Import legt keine Feldvorlage mit einer dieser Kennungen neu an und
ändert die Kernfeldvorlagen der Artikeltypen einer Einrichtung nicht; ein
Paket, das das versucht, wird in jedem Modus mit einer Meldung abgewiesen.
Entfernen Sie die Feldvorlage dann aus der Paketdatei oder wählen Sie sie
beim Import ab. Eine lose Feldvorlage mit einer dieser Kennungen, die keinem
Artikeltyp zugeordnet ist, reist wie jede andere Vorlage mit. Schnellvorlagen werden mit ihren zulässigen
Vorbelegungen exportiert. Bei doppelten Sortierpositionen nummeriert der
Export die betroffenen Blöcke in ihrer sichtbaren Reihenfolge neu und meldet
das. Die Datenbank bleibt dabei unverändert. Das Kommando benötigt dieselbe
Betriebsrolle wie `load_package`.

## Pakete in der Oberfläche anwenden

Unter **Verwaltung → Konfigurationspakete** exportiert die
Anwendungsbetreuung die gesamte Konfiguration oder eine Auswahl. Beim
Upload und bei der Übernahme aus dem Katalog bestätigen Sie zuerst Ihr
Passwort. Die Auswahl eines Typs umfasst seine Feldvorlagen.

| Einstellung | Wirkung auf vorhandene Einträge |
|---|---|
| **Behalten** | Vorhandene Definitionen bleiben erhalten. Die Vorschau zeigt Abweichungen. |
| **Angleichen** | Zulässige Änderungen werden angewendet. Die Vorschau zeigt die bisherigen und neuen Werte. |
| **Als Kopie importieren** | Gleiche Typen und Feldvorlagen werden wiederverwendet. Abweichungen erhalten eigene Slugs und inaktive Kopien. Verweise im Paket zeigen auf die Kopien. |

Aufbewahrungsfristen übernehmen Sie mit dem eigenen Häkchen. Die
Vorschau zeigt andernfalls die zurückgehaltenen Fristen. Bei mehr als
500 Konfigurationsobjekten oder mehr als 1.000 Datensätzen, die wegen
einer Schutzänderung zu prüfen sind, verwenden Sie `load_package`.
Laden Sie in der Vorschau die Sicherung des bisherigen Stands herunter.
Die Sicherung stellt per **Angleichen** Werte vorher vorhandener Objekte
wieder her. Neu hinzugekommene Objekte bleiben erhalten.
Grenzen: Einen beim Import an einem vorhandenen Typ gesetzten Systemtyp
nimmt die Sicherung nicht zurück; das Einspielen der Sicherung bricht dann mit einem Konflikt ab.
Ein beim Import gesetzter Berichtsschlüssel an Typ oder Feldvorlage
bleibt stehen. Aufbewahrungsfristen stellt die Sicherung nur mit
gesetztem Häkchen wieder her. Neue Auswahloptionen, die inzwischen
verwendet werden, lassen sich nicht entfernen; auch dann bricht das
Einspielen ab. Im Audit stehen Prüfsummen und Zähler.

Der [Einrichtungsexport](facility-export-schema.md) archiviert
Einrichtungsdaten und nutzt ein eigenes Format. Konfigurationspakete
übertragen die hier beschriebenen Konfigurationsobjekte zwischen
Einrichtungen.

## 5. Pakete pflegen — die Regeln, die weh tun

Diese Punkte sind die häufigsten Fehlerquellen. Sie gelten für den Standardkatalog genauso wie für Community-Pakete.

**Identität**

- **Slugs nie ändern.** Ein geänderter Slug ist ein neues Objekt — in jeder Einrichtung, die das alte Objekt trägt, entsteht ein Duplikat. Wer einen anderen Slug will, legt einen neuen Typ an und deaktiviert den alten.
- **`system_type` immer mitführen**, wo einer existiert (`ban`/`crisis`). Fehlender Schlüssel bedeutet `null`, und `Wert → null` ist ein Fehler, der den ganzen Lauf abbricht. Für die sieben entfallenen Werte gilt das **nicht** mehr: sie sind ersatzlos aus dem Paket zu nehmen (bis dahin entfallen sie beim Laden mit einer Warnung).
- **`report_key` mitführen**, wo eine Berichtszuordnung gewollt ist. Weglassen ist gefahrlos (der Bestand bleibt unangetastet), aber dann entscheidet allein, was schon in der Einrichtung steht — ein frisch angelegter Typ erscheint in **keinem** Bericht. Ein *abweichender* Wert gegen einen gesetzten Bestandswert bricht dagegen den ganzen Lauf ab.
- **`entity_type` immer mitführen**, wenn der Typ kein Ereignis-Typ ist. Fehlt der Schlüssel, gilt `event` — bei einem Bestandstyp mit `client`/`case` ist das ein Immutabilitäts-Fehler.
- **`field_type` (und bei Bedarf `is_encrypted`) immer mitführen.** Fehlt `field_type`, gilt `text`; gegen eine bestehende Vorlage mit einem anderen Typ ist das ein Immutabilitäts-Fehler, der den **gesamten** Lauf abbricht. Kein stiller Footgun — der Fehler ist laut und pfadgenau —, aber ein völlig vermeidbarer Abbruch, der beim Weiterreichen eines Pakets erst beim Empfänger auftritt.

**Optionen**

- **Verwendete Options-Slugs nicht umbenennen oder entfernen.** Der Paketlader weist das Entfernen eines in auswertbaren gespeicherten Werten einschließlich Papierkorb und Ereignishistorie, Feldbedingungen, Schnellvorlagen oder einem weiterhin gültigen Default verwendeten Slugs als Fehler zurück, auch im Trockenlauf. Setzen Sie stattdessen `is_active: false`; Bezeichnungen dürfen geändert werden. Nicht verwendete Optionen dürfen entfernt werden; der Loader meldet dies als Warnung. Das gilt auch, wenn die Liste durch Weglassen von `options` geleert würde. Ereignis-, Personen- und Fall-Schreibpfade einschließlich der geschützten Modell- und Bulkwege, Schnellvorlagen beim Modell-Save sowie Feldbedingungen über die Konfigurationsservices und den Modell-Save prüfen neue Auswahlreferenzen unter derselben Konfigurationssperre gegen den aktuellen Optionsbestand; unveränderte bestehende Auswahlwerte bleiben speicherbar. Direkte `QuerySet.update`- und Bulk-Schreibwege für Schnellvorlagen und Feldbedingungen sowie beliebige SQL-Updates sind davon nicht abgesichert; beschädigte verschlüsselte Werte können nicht als Verwendung ausgewertet werden.
- **Bei `select`/`multi_select` immer die vollständige Optionsliste mitführen.** `options` weglassen leert die Liste — es gibt hier **kein** „nicht anfassen".

**Bedingungen**

- `conditions` **weglassen**, wenn das Paket sich nicht um Bedingungen kümmert. Ein leeres `conditions: []` löscht alle per UI gepflegten Regeln des Typs.

**Gruppen**

- **Nie die letzte Gruppe eines Typs aus dem Paket entfernen.** Achtung, zwei Pfade: `load_package` entfernt **nie** eine Gruppe (v1 ist additiv, siehe Semantik-Tabelle in § 3). Nur der **Seed** räumt verwaiste Gruppen des Standardkatalogs auf (`_delete_orphan_field_groups`) — und auch dort nur, wenn das Paket für den Typ mindestens eine Gruppe deklariert. Sauberer Weg in beiden Fällen: erst die Felder aus der Gruppe nehmen, die leere Gruppe im Paket stehen lassen.

**Rücksync — was ein Lauf überschreibt**

Beim Angleichen können Paketwerte auch Einstellungen überschreiben, die zwischenzeitlich in der Konfigurationsoberfläche geändert wurden.

| Was | Folge eines Laufs |
|---|---|
| `name` des Typs | wird zurückbenannt — bei einem gleichnamigen betreiber-eigenen Typ bricht der Lauf am Unique-Constraint `(facility, name)` ab, bis das manuell aufgelöst ist |
| `sensitivity`, `min_contact_stage` | zurückgesetzt — bei Typen mit `system_type: ban` auf die im Paket stehende Stufe, die dort Pflicht ist; ein Lauf kann sie also ändern, aber nie entfernen |
| `icon`, `color`, `sort_order` am Typ | übernommen, wenn der jeweilige Schlüssel im Paket steht |
| `sort_order` der Feldzuordnungen | zurückgesetzt — auch bei Typen **ohne** Gruppen; eine per Drag-and-Drop geänderte Reihenfolge geht verloren |
| `help_text`, `options_json` der Vorlage | zurückgesetzt |
| `sensitivity` der Vorlage | zurückgesetzt — eine **Absenkung** wird zusätzlich als Warnung gemeldet |

**Ausnahme `default_value` der Vorlage:** Der Default ist Tri-State: Fehlt der Schlüssel, bleibt ein per Konfigurationsoberfläche gepflegter Default stehen; `null` oder `""` löscht ihn bewusst. Ein **Wert** dagegen ist ein normaler Rücksync und setzt sich bei jedem Lauf durch: Die mitgelieferten Pakete führen einen Default für ihre Zahlenfelder, deshalb stellt ein erneutes Anwenden einen abweichend gepflegten Wert (z. B. `dauer` = 30) auf den Paketwert zurück. Einzelne Felder lassen sich nicht vom Rücksync ausnehmen; wer einen eigenen Default behalten will, wendet das Paket nicht erneut an oder lässt in einer eigenen Paketdatei (`load_package --file`) den Schlüssel `default_value` des Felds weg.

**Ausnahme `min_value`/`max_value` der Vorlage (#1934):** anders als die übrigen Vorlagenwerte oben sind die beiden Zahlengrenzen **kein** bedingungsloser Rücksync mehr, sondern Tri-State wie `tally_enabled`: Fehlt der Schlüssel, bleibt eine per Konfigurationsoberfläche gepflegte Grenze stehen. Ein Lauf setzt sie nur, wenn das Paket einen Wert **oder** ein bewusstes `null` mitführt.

**Senkt** ein Lauf die **effektive** `sensitivity` (am Typ oder an der Vorlage), meldet der Report zusätzlich eine Warnung „Zugriffsschranke gesenkt“. Die Anwendung bleibt erlaubt — aber bereits erfasste Werte werden damit für zusätzliche Rollen lesbar, und ein `--dry-run` zeigt das vorab. Anhebungen sind still.

Maßgeblich ist die **effektive** Sensibilität `max(Typ, Feld)`, nicht der rohe Feldwert. Eine Feld-`sensitivity` von `""` heißt „erbt vom Typ" (nicht Rang 0): Wird eine Vorlage von `elevated` auf `""` gesetzt, während der referenzierende Typ selbst `elevated` (oder höher) ist, ändert sich effektiv **nichts** — dann **keine** Warnung. Sinkt die effektive Schranke dagegen für mindestens einen referenzierenden Typ (z. B. dieselbe Absenkung unter einem `normal`-Typ), wird gewarnt. Ist die Vorlage noch keinem Typ zugeordnet, greift ein konservativer Roh-Vergleich (`""` ⇒ Rang 0).

Bei v2-Paketen übernimmt der Modus „Angleichen“ `is_active` und `description` am Typ und `is_active` an der Vorlage, wenn der jeweilige Schlüssel angegeben ist. `retention_days` wird nur mit ausdrücklicher Fristenübernahme angewendet. Fehlt einer dieser Schlüssel, gilt am vorhandenen Objekt der gespeicherte Wert weiter.

**Konflikte, die den ganzen Lauf abbrechen**

1. Eine einrichtungseigene Feldvorlage auf einem Paket-Slug mit abweichendem `field_type` oder `is_encrypted`. Auflösung: eigene Vorlage auf einen anderen Slug bringen oder den Paket-Slug ändern.
2. Ein Namenskonflikt beim Rückbenennen (siehe Tabelle oben).

In beiden Fällen wird **nichts** angewendet, auch nicht für die übrigen Typen — der Report zeigt trotzdem, was ohne den Konflikt passiert wäre.

**Geltungsbereich eines Imports**

- Der Importdienst protokolliert Importe, die ihn erreichen, mit `CONFIG_IMPORT`. Die [Audit-Regeln](#4-managepy-load_package) erklären, welche Läufe protokolliert werden.
- Ein Paket wirkt immer auf **genau eine** Einrichtung. Für mehrere Einrichtungen den Befehl je Facility-UUID wiederholen.

---

## Siehe auch

- [ADR-037 — Konfigurationspakete und entitätsübergreifende dynamische Felder](adr/037-konfigurationspakete-dynamische-felder.md)
- [ADR-039 — Owner-generische Dateianhänge](adr/039-owner-generische-dateianhaenge.md) — löst die Sperre „Datei-Felder nur an Ereignis-Typen" ab
- [ADR-036 — Globale Block-Sequenz für Feldgruppen und ungruppierte Felder](adr/036-globale-block-sequenz-feldordnung.md)
- [ADR-035 — Evaluator-Semantik der bedingten Feldlogik](adr/035-evaluator-semantik-bedingte-feldlogik.md)
- [ADR-024 — Slug-basierte, stabile Identifikatoren](adr/024-slug-based-identifiers.md)
- [`src/core/packages/default.yaml`](../src/core/packages/default.yaml) — Standardkatalog als vollständiges Beispiel
- [Admin-Guide](admin-guide.md) — Betrieb, Schlüsselrotation, Backup
