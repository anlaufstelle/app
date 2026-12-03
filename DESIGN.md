---
version: 1
surface: product
token_source: src/static/css/input.css
omitted:
  - section: colors
    reason: Runtime CSS variables and tailwind.config.js own the existing themes.
  - section: typography
    reason: Existing self-hosted DM Sans and DM Mono remain canonical.
  - section: spacing
    reason: Existing Tailwind utilities and shared components own geometry.
  - section: rounded
    reason: Existing components use 10px panels and pill-shaped chips.
---

# Anlaufstelle: bestehende Anwendungssprache

Die Anwendung unterstützt den Arbeitsalltag sozialer Einrichtungen. Dichte,
lesbare Listen und vertraute Bedienelemente haben Vorrang. Die Feldfilter erweitern
Kontakte-, Personen- und Falllisten. Datensatzlisten stehen in einem
Tabellenrahmen mit einer Werkzeugleiste, den Zeilen und einer Fußzeile. Gespeicherte
Filter, persönliche Spalten und Sammelaktionen verwenden diesen Rahmen.

## Gestaltung und Laufzeit

Die bestehenden hellen und dunklen Themen stehen in
[input.css](src/static/css/input.css). [tailwind.config.js](tailwind.config.js)
ordnet `canvas`, `surface`, `ink`, `subtle` und `accent` den CSS-Variablen zu.
Neue Bedienelemente verwenden diese Rollen, die vorhandenen selbst gehosteten
Schriften und die Abstände der Geschwisterlisten. Es entsteht kein zweites Theme.

## Canonical UI Map

| Capability | Canonical owner | Source of truth | Allowed variants | Verification |
|---|---|---|---|---|
| Select/Listbox | Native select in existing list filter forms | Kontakte-/Fallliste und Wissensredaktion | Platform-owned popup | Keyboard and narrow browser viewport |
| Date | Native date input with app_date_attrs | date_input template tags | Platform-owned calendar | Locale, keyboard and range tests |
| Table frame | `.list-frame`, `.list-toolbar`, `.list-footer`, `.list-menu` and `.list-table` in src/static/css/input.css; components/_pagination.html, _list_error.html and _list_loading.html | input.css component classes | Frame for record lists; `.list-table` rows become labelled cards below sm via `data-label`; footer with entry range and page links; dimmed rows while loading, retry notice on failure | Render and narrow browser viewport tests |
| Report preview | core/statistics/partials/report_panel.html | Protected report projection and facility report settings | Table or optional chart with a native details table containing every chart row; the chart region carries a screen-reader sentence pointing to „Daten als Tabelle“ | Suppression, no JavaScript, HTMX and keyboard checks |
| Form | components/_filter_bar.html (the one toolbar, `list-toolbar`), _list_filter_chips.html, _entity_list_filter_form.html and _field_filters.html | Shared list controls | GET, HTMX, full page without JavaScript; chip row only while filters are active | Unit and browser tests |
| Disabled buttons | `.btn-primary` and `.btn-secondary` in `input.css` | Native `disabled` or `aria-disabled="true"` | Neutral fill, dashed outline and legible text in both system color schemes. A focused control keeps the focus indicator. | Pending field load, missing article type and rendered text contrast |
| Field template form | FieldTemplateForm, components/_form_field.html and the options editor | Field type registry, protection rules and report definitions | Anlegen, Kopieren, Bearbeiten; native type-specific controls with server-validated fallback | Form, mobile and keyboard checks |
| Field template usage | Shared usage view on the edit, delete and confirmation pages | Field assignments and visibility conditions | Removing confirms the single assignment with the conditions it deletes and the entries that keep their stored value; stored article values block the removal on the confirmation page itself, which points to deactivating. Deactivating confirms the effects for all assigned types. | Links, deletion blocks and stored values |
| Document type form | DocumentTypeForm, components/_form_field.html and the Strichliste policy | Entity scope, immutable values, field protection and report registry | Anlegen und Bearbeiten; native selections with form validation without JavaScript | Form tests, keyboard, and narrow browser viewport |
| Change the documentation type | Native type select, shared type-switch dialog and dynamic fields partial | Server-provided field assignments and preserved form input | Keep shared values, confirm every named loss including values from a quick template or from „Speichern & nächster Kontakt“, retry failed loading, and return focus to the select | Unit checks for dates, file selection, validation and keyboard; Chromium check of the article editor |
| Document type preview | Shared dynamic fields, native role select and administrator-only config detail | Editor role gates and field visibility policy | Blank preview for the selected role; hidden fields identified separately; GET works without JavaScript | Role, facility, HTMX refresh, and keyboard checks |
| Search | partials/_search_field_control.html with `list_search` | Header and search page | One visible field; on list pages it filters the list and the global dropdown opens on request; no local case or field-template search field. System lists use the same header control for the current list only. The file list names the MIME type as its search scope | Search, IME, scope and keyboard tests |
| Personal filter and named view | components/_saved_list_filters.html (menu „Ansichten“) and core/saved_filters/page.html | SavedListFilter service | Load/save/manage, personal default view on blank entry, encrypted views and legacy filters, no-JS and conflict states | Owner, revalidation and no-JS tests |
| Table ordering | components/_list_sort_link.html (column header) and _list_sort_select.html (select below md) | list_ordering service and shared column catalogue | One column; header cycle ascending, descending, default order; no-JS, nulls last; flat dated contacts under explicit sorting | Role, typed-value, full-result pagination, keyboard and narrow browser tests |
| Column selection | core/list_columns/edit.html, reached via „Ansichten › Spalten anpassen“ | Server catalogue | Searchable grouped list with one button per entry, Up/Down, Save/Reset | Role, conflict and no-JS tests |
| Responsive table | components/_list_columns_table.html, _list_id.html, _list_column_cell.html, _list_column_controls.html | Shared column context | Selected values open the row record. If a row has no usable value among the linked columns, the actions area offers Öffnen. | Render, narrow browser viewport and batched-query tests |
| Table selection | components/_list_bulk_toolbar.html, _list_bulk_master.html and _list_bulk_checkbox.html | Existing domain-action matrix | Selection bar shown by CSS `:has(:checked)` in input.css, also without JavaScript; replaces the toolbar from md, sheet on phones; current page only; separate POST preview/confirmation | Role, stale-state, partial-result and keyboard tests |
| Facility legal holds | Existing list frame, native selects and Datenschutz subnav | Facility-wide register under Datenschutz, configuration under facility settings | Active holds by default, overdue reviews first, target links respect record visibility | Role, filters and narrow browser viewport |
| Record legal hold status | `core/partials/_legal_hold_status.html` next to the detail title | Existing active-hold and record visibility checks | Read-only detail keeps reading and authorized hold management available, with protected editing controls omitted | Direct and inherited hold, role, expiry, localization and narrow browser viewport |
| Article holds | Existing settings fieldsets, list frame, and article cards | Legal Holds in facility settings and the Knowledgebase editorial area | Accessible checkboxes, separate hold form, protected read view, dated review and justified release | Role, keyboard and narrow browser viewport |
| Article trash | Shared list frame and pagination, article confirmation page, existing deletion-request review | Papierkorb der Wissensredaktion | Rollenabhängiger Zugriff, Bestätigung auf eigener Seite, Tabellenzeilen mobil mit Feldlabels | Chromium mit beiden Löschverfahren und schmalem Viewport |
| Home and timeline | Home view, role dashboard, timeline view and the shared navigation | Role dashboard and offline navigation | Role-specific home at `/` after sign-in, from the logo and the menu, also at `/start/`; timeline online and offline at `/timeline/`; older `/` links with timeline filters keep them on the way there | Navigation, legacy link and offline fallback checks |
| Handover | Existing timeline date and shift selection, note and summary | Sidebar and mobile More menu | Dedicated online page at `/handover/` with its own menu icon when enabled. Legacy links with `?view=uebergabe` retain date and shift, or lead to the timeline while the module is off. Records opened from the handover link back to it. | Role, module, saved link and narrow menu checks |
| Quick actions | partials/_quick_create_actions.html and _quick_create_pin.html | Existing role-gated links | Desktop disclosure in the scrollable sidebar area; mobile primary action + disclosure; native order select | Pins, focus, storage-failure and role tests |
| Tally | Zeitstrom tally tiles and value dialog | Central tally eligibility and offline snapshot | One action stretches over the tile; short single choices have separate 44 px targets; mixed values use native controls. Native constraints also guard offline submissions before queueing. | Keyboard, mobile, undo, offline replay and stale options |

## Filterverhalten

[ADR-052](docs/adr/052-strukturierte-feldfilter.md) beschreibt Berechtigungen und
Feldsemantik. Eigene Feldbedingungen setzen einen Typ voraus. Mehrere Werte eines
Feldes gelten als ODER, verschiedene Felder als UND. Typwechsel entfernen die
zugehörigen Bedingungen. Chips und Seitenlinks erhalten den normalisierten Zustand
in der URL. Der Abschnitt **Ausschließen** verwendet dasselbe Panel und einzeln
entfernbare Chips. Feldwerte und Kontakt-Verknüpfungen werden nicht automatisch im Browser
gespeichert. Ungültige Werte verschwinden ohne Fehleranzeige oder Existenzhinweis.

Der Kontaktblock für Personen und Fälle bietet „mit“ und „ohne sichtbaren passenden Kontakt“. Zeitraum und Modus bleiben auch ohne Kontakttyp sichtbar. Feldbedingungen erscheinen erst nach der Typwahl.

Labels, fieldset/legend und native Eingaben bleiben über Tastatur bedienbar.
Ein expliziter Filtern-Knopf funktioniert ohne JavaScript; HTMX lädt bei Typwechsel
die zugehörigen Felder nach. Jede Liste hat genau eine Werkzeugleiste (`list-toolbar`):
links Schnellfilter und der Knopf **Filter (n)**, rechts der Name der geladenen
Definition und das Menü **Ansichten**. Die Chip-Zeile erscheint nur bei aktiven
Filtern. Filter-Panel und Menü (`list-menu`) öffnen am Desktop unter ihrem Knopf,
mobil als Blatt am unteren Rand; Escape schließt sie und gibt den Fokus an den Knopf
zurück. Leermeldung und Fußzeile gehören zur Ergebnisliste; die Fußzeile nennt den
angezeigten Bereich auch bei nur einer Seite.

Löschanträge öffnen standardmäßig mit dem Status **Ausstehend**. Der Statusfilter
wechselt zur jeweiligen paginierten Liste. Sammelaktionen gehören zu den offenen
Anträgen. Navigation, Überschrift und gespeicherte Ansichten nennen die Liste
unter `/events/` **Ereignisse**.

## Persönlicher Zustand und Ausgabe

Die gemeinsame Sortierung gilt für die gesamte gefilterte Treffermenge vor der Pagination.
Sortierbare Überschriften verwenden echte Links, sichtbare Richtungszeichen und `aria-sort`
und wechseln in drei Schritten: aufsteigend, absteigend, Standardreihenfolge. Unterhalb
von md ersetzt das native Auswahlfeld **Sortierung** in der Werkzeugleiste die Überschriften;
ohne JavaScript steht **Sortieren** daneben.
Eine Spalte, beide Richtungen, fehlende Werte zuletzt und stabile Gleichstände bilden den
Vertrag. Filter und ausgewählte Ansicht bleiben erhalten; Sortierwechsel setzen die Seite
zurück. Nicht sortierbare Feldarten sind sichtbar bezeichnet. Kontakte behalten bei
flacher Ausgabe unter ausdrücklicher Sortierung Datum und Zeitpunkt. Die bestehenden
Farben, Typografie und Abstände bleiben die gestalterischen Eigentümer.

Reine Filter werden ausdrücklich geladen. Gesamtansichten können als persönlicher
Standard für einen Listenaufruf ohne Parameter festgelegt werden. Explizite
Adressen und **Alle zurücksetzen** haben Vorrang. Änderungen zeigen **geändert**. Ansichten umfassen Bedingungen, Spaltenreihenfolge
und Sortierung. Eine veraltete oder nicht mehr zulässige Bedingung, Spalte oder Sortierung
verhindert die ganze gespeicherte Abfrage. Die Anpassungsseite zeigt nur verfügbare Angaben
und übernimmt eine weiterhin zulässige Sortierung; erst ausdrückliches Speichern ändert
die Definition. Speichern und Löschen verwenden POST mit Konflikterkennung; Namen und
Definitionen bleiben aus Browser-/Offline-Speicher. Aktive Ansichten verändern weder die
persönliche Spalten-Rückfallauswahl noch andere Definitionen. Der begrenzte serverseitige
Spaltenentwurf enthält nur Strukturkennungen und Schema-Fingerprint und wird erneut
validiert; veraltete Revisionen oder Entwürfe verlangen erneutes Laden. Bestehende reine
Filter bleiben erhalten; Freitextsuche und geteilte Definitionen gehören nicht zu den
gespeicherten Ansichten. Reihenfolge und Sichtbarkeit gelten auf Desktop und
Mobilgeräten gleich.
Verknüpfte Werte sind als aktuell gekennzeichnet. Leere, nicht passende, unlesbare
und eingeschränkte Werte sind getrennte Zustände; 0/Nein werden nicht als leer behandelt.
Die Badge-Einstellung einer Feldvorlage gilt für angezeigte Werte in Personen-, Kontakt- und Falllisten.
„Erstellt von“ ist eine persönliche Spalte. Ist ein Konto sichtbar, zeigt und
sortiert die Liste nach Anzeigename, vollem Namen oder Benutzername in dieser
Reihenfolge; Konten anderer Einrichtungen heißen „Nicht verfügbar“, auch bei „Gelöscht
von“ und im Importlauf (`record_user`). Der Link zum Eintrag steht bei seiner ID. Sie zeigt
die ersten acht Zeichen, die volle Kennung steht in `title`, und das Ziel ist mindestens
44 × 44 px groß. Titel und Pseudonyme zeigen den lesbaren Namen der Zeile; der zugängliche
Linkname beginnt mit der Kurzform und nennt dann den Eintrag. Aktionen
behalten ihre eigenen Bedienelemente. In persönlichen Ansichten steht die ID
immer beim Einstieg in den Eintrag, auch bei älteren gespeicherten Spalten.

Die Header-Suche steht neben **Schnell verlassen**. Der Knopf ist standardmäßig
sichtbar und kann im Profil unter **Mitschauen-Schutz** ausgeblendet werden. Wenn
er sichtbar ist, folgt er in der Tastaturreihenfolge direkt auf den Skip-Link.
Mobil steht **Verlassen** links vom Suchfeld; bleiben daneben keine 9rem, etwa bei
200 % Zoom, rückt die Suche in eine eigene Zeile darunter. Der Titel der Hauptlisten und die
Rücknavigation stehen unter dieser Zeile. Auf Listenseiten (`list_search`) filtert
das Header-Feld die Liste; die Vorschläge der globalen Suche öffnen erst über
**Überall suchen** oder Pfeil-nach-unten. Unter 400 px zeigt der Knopf zum
Öffnen der globalen Vorschläge einen Globus. Eigene Suchfelder der Fall- und
Feldvorlagenliste gibt es nicht; ohne JavaScript steht ein Suchfeld im Filterformular.
Auf der Verwaltungsübersicht schlägt das Header-Feld Feldvorlagen nach Name und
Slug vor. Enter öffnet die gefilterte Feldvorlagenliste, die Fußzeile bietet
zusätzlich den Sprung zur globalen Suche.
Auf den Unterseiten von **Ansichten** entfällt die Header-Suche. Im Spalteneditor
grenzt die Eingabe unter **Angaben hinzufügen** den geladenen Katalog direkt ein.
Ohne JavaScript übernimmt **Suchen** diese Funktion.
Während einer HTMX-Antwort neu eingegebene Filterwerte bleiben erhalten. Die
Listensuche wartet auf abgeschlossene IME-Eingaben.
Der Rücklink auf Objektseiten führt zur zuletzt geöffneten internen
Leseseite mit ihren Filtern. Der Browser stellt den passenden Verlaufseintrag
einschließlich Scrollposition wieder her. Ohne bekannte Leseseite greift das
registrierte Standardziel.

**Aktivitäten.** Der gemeinsame Tabellenrahmen verwendet die Kopfsuche und
native Filter für Aktion, Objekttyp, Datum und Schicht. Die Beschreibung
öffnet Details mit einem nativen Aufklappelement in derselben Zelle, auch
per Tastatur und ohne JavaScript. Die Tabelle ist serverseitig paginiert.

**Schnellvorlagen.** Die Vorlagen stehen oberhalb des Anlageformulars und
sind nach Träger und Leserecht ausgewählt. Eine weitere Vorlage öffnet nach
einer Änderung oder fehlgeschlagenen Prüfung einen neuen Tab. Ohne JavaScript
öffnen Vorlagen immer einen neuen Tab. Die Verwaltung verwendet die typisierten
Felder, die üblichen Formularmeldungen und den gemeinsamen Tabellenrahmen.

**Wissen.** Der Bereich verwendet dieselbe Kopfzeilensuche, dieselben
Feldvorlagen und denselben Formularaufbau. Die Übersicht gruppiert Artikel
nach Kategorie. Kategorieauswahl und Kopfsuche filtern die veröffentlichten Fassungen gemeinsam.
In der Leseansicht führt ein Inhaltsverzeichnis zu den
Überschriften, auf schmalen Ansichten steht es vor dem Artikeltext.
Markdown-Tabellen behalten ihre Spalten und lassen sich bei Überbreite innerhalb
des Artikels horizontal scrollen. Die Redaktion verwendet den gemeinsamen Tabellenrahmen mit Titel, Kategorie,
Status und Änderungsdatum. Kopfzeilensuche, Status und Kategorie filtern die
aktuell gezeigte Fassung. Aktive Bedingungen sind einzeln entfernbar. Die
Trefferzahl steht bei der Liste und wird vorgelesen.
Archivierte Titel öffnen eine schreibgeschützte Detailansicht für die
Redaktion. Die Reaktivierung zeigt vorab, ob der Artikel wieder für das Team
erscheint.
Bei mehr als einem Artikeltyp zeigt das Anlageformular eine native Auswahl.
Die Zusatzfelder erscheinen bei der Auswahl und bleiben per „Zusatzfelder laden“
auch ohne JavaScript erreichbar. Eine Rückfrage nennt die beim Wechsel zu
verwerfenden Angaben. Titel, Kategorie und Text bleiben im Formular.
Die Leseansicht zeigt die Zusatzfelder in Reihenfolge und Feldgruppen des Formulars.
Die Redaktionsliste übernimmt das gemeinsame Ansichten-Menü, die Spaltenwahl,
die Sortierung und die Sammelauswahl mit Prüfseite. Das Filterpanel zeigt die sichtbaren
filterbaren Zusatzfelder der Artikeltypen. Eine Typauswahl begrenzt sie auf diesen Typ.
Eine gespeicherte Ansicht
verknüpft die Bedingungen mit der Spaltenreihenfolge und Sortierung.
In der Redaktion können sichtbare Spalten den Artikel öffnen. Standard ist der
Titel. Die Spalte **Aktionen** steht am Ende und enthält **Öffnen**, wenn die
Zeile keinen Spaltenlink hat. Sie enthält auch die veröffentlichte Fassung oder
die Reaktivierung. Die Zeile bleibt für Auswahl und Textmarkierung verfügbar.
Unter **Filter** steht der Änderungszeitraum mit denselben Vorgaben und
Datumseingaben wie in der Ereignisliste. Gespeicherte relative Zeiträume
werden beim Laden neu berechnet.
Die Redaktion heftet persönliche Filter in der jeweiligen Filterverwaltung
an und löst sie dort wieder. Ein Link in der Werkzeugleiste lädt den Filter
über denselben Weg wie das Ansichten-Menü. Die angehefteten Filter gehören
zum Konto und stehen in jeder persönlichen Ansicht bereit.
Die Artikelstatistik in der Redaktion steuert Gesamtzahl, Aufschlüsselungen
und Zeitverlauf mit einem gemeinsamen GET-Formular. Der Zeitverlauf stellt
Balken neben lesbare Zahlen. Verschobene Artikel zählen ab der
Wiederherstellung aus dem Papierkorb erneut. Artikel mit aktiver
Aufbewahrungssperre zählen nicht mit, nach Aufhebung der Sperre wieder.

Schnellaktionen verwenden serverseitig freigegebene Links. Pins und Sortiermodus
sind browserlokal je Konto/Einrichtung; automatische Reihenfolge ändert sich erst
beim Seitenaufruf, bewusste Änderungen sofort mit Fokuserhalt. Pin-Schalter sind
44 px groß und behalten ihren zugänglichen Namen bei geändertem `aria-pressed`.

Sammelauswahl gilt nur auf der aktuellen Seite und wird bei Filter-/Seitenwechsel
verworfen. Die Auswahlleiste erscheint erst mit der ersten markierten Zeile: ab md
anstelle der Werkzeugleiste, mobil als Blatt am unteren Rand. Sie bleibt außerhalb
der Filter-GET-Formulare. Vor Ausführung zeigt die
Bestätigung Wirkung und Ausschlüsse je Eintrag; danach erscheinen echte Einzelresultate
mit Rückweg beziehungsweise Link zur Einzelprüfung. Die mobile und Desktop-Auswahl
bezeichnen dieselben Objekte, ohne doppelte Ausführung.

**Startseiten.** Operative Rollen sehen ihre Bausteine getrennt vom Zeitstrom. Leitung und Systemadministration behalten ihre eigene Übersicht. Das persönliche Layout speichert nur Baustein-Kennungen und Reihenfolge. Verschieben, Ausblenden und Rücksetzen funktionieren über native Formulare mit Tastatur.

**Hausverbote auf der Startseite.** Pro Ansicht steht genau eine Detailliste. Der Zähler öffnet sie auch bei ausgeblendetem Baustein. Der Detailschalter gehört zum gemeinsamen Formular. Er speichert die Wahl für die aktuelle Liste in der Sitzung. Die Live-Aktualisierung richtet sich nach sichtbaren Einträgen und Layout.

### Gemeinsame Tabellen in Fachbereich und Verwaltung

Die Werkzeugleiste der Redaktion ist das Muster für eigenständige Übersichten.
Persönliche Ansichten verwenden den vorhandenen Spalteneditor und die
gespeicherten Filter. Die Verwaltung der eigenen Einrichtung und die
Systemverwaltung speichern ihre Ansichten im jeweiligen Geltungsbereich.
Suche, Filter und Sortierung werden vor der Seiteneinteilung angewendet.
Bei Datei- und Auditlisten bleiben Kontextlinks, Berechtigungen und
Exportpfade an den vorhandenen Fachregeln ausgerichtet.

In **Spalten anpassen** legen Kontrollkästchen **Eintrag öffnen** fest, welche
sichtbaren Werte zum bestehenden Detailziel ihrer Zeile führen. Die Auswahl
gehört zu den persönlichen Spalten oder zur benannten Ansicht. Zeilen mit einem
Detailziel erhalten **Öffnen** unter **Aktionen**, wenn keine gewählte Spalte
einen verlinkbaren Wert anzeigt. Download, Auswahl und Fachaktionen verwenden
eigene Bedienelemente. Tabellen mit Summen oder reinen Aktionen zeigen ihre
vorhandenen Bedienelemente.

Die Aufgabenliste nutzt die gemeinsame Auswahlleiste mit sichtbarer Anzahl
und einem klaren Geltungsbereich. Der Offline-Vorrat der Personenliste,
die Tagesgruppen für Kontakte und die Auswertung von Berichtshistorien
folgen weiterhin den jeweiligen Fachdaten.

**Berichtsspalten.** Berichtskarten und Berichtsspalten nutzen dieselben Schaltflächen zum Verschieben und dieselbe Statusansage. Die Spaltenauswahl verwendet native Checkboxen. Vorschau und Downloads übernehmen die gemeinsame geschützte Datenprojektion.

**Module und Offline-Ansicht.** Navigation und Schnellaktionen folgen den wirksamen
Einrichtungsmodulen und der Rolle. Der gemeinsame Seitenrahmen kennzeichnet den
lokalen Datenstand. Lokal verfügbare Filter und Aktionen gehören zum jeweiligen
Arbeitsbereich und bewahren beim Rückweg den gewählten Ausschnitt.
