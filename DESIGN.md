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
Kontakte-, Personen- und Falllisten. Gespeicherte Filter, persönliche Spalten und
Sammelaktionen verwenden dieselben Listenflächen.

## Gestaltung und Laufzeit

Die bestehenden hellen und dunklen Themen stehen in
[input.css](src/static/css/input.css). [tailwind.config.js](tailwind.config.js)
ordnet `canvas`, `surface`, `ink`, `subtle` und `accent` den CSS-Variablen zu.
Neue Bedienelemente verwenden diese Rollen, die vorhandenen selbst gehosteten
Schriften und die Abstände der Geschwisterlisten. Es entsteht kein zweites Theme.

## Canonical UI Map

| Capability | Canonical owner | Source of truth | Allowed variants | Verification |
|---|---|---|---|---|
| Select/Listbox | Native select in existing list filter forms | Kontakte-/Fallliste | Platform-owned popup | Keyboard and narrow browser viewport |
| Date | Native date input with app_date_attrs | date_input template tags | Platform-owned calendar | Locale, keyboard and range tests |
| Form | components/_filter_bar.html, _entity_list_filter_form.html and _field_filters.html | Shared list controls | GET, HTMX, full page without JavaScript | Unit and browser tests |
| Search | partials/_search_field_control.html | Header and search page | One visible global field; local case/config search remains scoped | Search, IME and keyboard tests |
| Personal filter and named view | components/_saved_list_filters.html and core/saved_filters/page.html | SavedListFilter service | Explicit load/save/manage, encrypted complete views and legacy filters, no-JS, stale/conflict states | Owner, revalidation and no-JS tests |
| Table ordering | components/_list_ordering.html and _list_sort_link.html | list_ordering service and shared column catalogue | One column, ascending/descending, default order, no-JS, nulls last; flat dated contacts under explicit sorting | Role, typed-value, full-result pagination, keyboard and narrow browser tests |
| Column selection | core/list_columns/edit.html | Server catalogue | Native grouped select, search, Up/Down, Save/Reset | Role, conflict and no-JS tests |
| Responsive table | components/_list_columns_table.html, _list_column_cell.html, _list_column_controls.html | Shared column context | Same cells on mobile/desktop; mandatory navigation/status/offline controls | Render and batched-query tests |
| Table selection | components/_list_bulk_toolbar.html and _list_bulk_checkbox.html | Existing domain-action matrix | Current page only; separate POST preview/confirmation; no-JS row selection | Role, stale-state, partial-result and keyboard tests |
| Quick actions | partials/_quick_create_actions.html and _quick_create_pin.html | Existing role-gated links | Desktop direct links; mobile primary action + disclosure; native order select | Pins, focus, storage-failure and role tests |

## Filterverhalten

[ADR-052](docs/adr/052-strukturierte-feldfilter.md) beschreibt Berechtigungen und
Feldsemantik. Eigene Feldbedingungen setzen einen Typ voraus. Mehrere Werte eines
Feldes gelten als ODER, verschiedene Felder als UND. Typwechsel entfernen die
zugehörigen Bedingungen. Chips und Seitenlinks erhalten den normalisierten Zustand
in der URL. Feldwerte und Kontakt-Verknüpfungen werden nicht automatisch im Browser
gespeichert. Ungültige Werte verschwinden ohne Fehleranzeige oder Existenzhinweis.

Labels, fieldset/legend und native Eingaben bleiben über Tastatur bedienbar.
Ein expliziter Filtern-Knopf funktioniert ohne JavaScript; HTMX lädt bei Typwechsel
die zugehörigen Felder nach. Das gemeinsame Filter-Panel öffnet am Desktop unter
seinem Knopf, mobil als Blatt am unteren Rand; Escape schließt es und gibt den
Fokus an den Knopf zurück.
Die vorhandene Leermeldung und Seitennavigation gehören weiterhin zur Ergebnisliste.

## Persönlicher Zustand und Ausgabe

Die gemeinsame Sortierung gilt für die gesamte gefilterte Treffermenge vor der Pagination.
Sortierbare Überschriften verwenden echte Links, sichtbare Richtungszeichen und `aria-sort`;
das native Auswahlfeld mit **Sortieren** bietet denselben Weg mobil und ohne JavaScript.
Eine Spalte, beide Richtungen, fehlende Werte zuletzt und stabile Gleichstände bilden den
Vertrag. Filter und ausgewählte Ansicht bleiben erhalten; Sortierwechsel setzen die Seite
zurück. Nicht sortierbare Feldarten sind sichtbar bezeichnet. Kontakte behalten bei
flacher Ausgabe unter ausdrücklicher Sortierung Datum und Zeitpunkt. Die bestehenden
Farben, Typografie und Abstände bleiben die gestalterischen Eigentümer.

Reine gespeicherte Filter und vollständige benannte Ansichten werden nur ausdrücklich
geladen; Änderungen zeigen **geändert**. Ansichten umfassen Bedingungen, Spaltenreihenfolge
und Sortierung. Eine veraltete oder nicht mehr zulässige Bedingung, Spalte oder Sortierung
verhindert die ganze gespeicherte Abfrage. Die Anpassungsseite zeigt nur verfügbare Angaben
und übernimmt eine weiterhin zulässige Sortierung; erst ausdrückliches Speichern ändert
die Definition. Speichern und Löschen verwenden POST mit Konflikterkennung; Namen und
Definitionen bleiben aus Browser-/Offline-Speicher. Aktive Ansichten verändern weder die
persönliche Spalten-Rückfallauswahl noch andere Definitionen. Der begrenzte serverseitige
Spaltenentwurf enthält nur Strukturkennungen und Schema-Fingerprint und wird erneut
validiert; veraltete Revisionen oder Entwürfe verlangen erneutes Laden. Bestehende reine
Filter bleiben erhalten; Freitextsuche, geteilte Definitionen und automatische Startansichten gehören
nicht zu den gespeicherten Ansichten. Reihenfolge und Sichtbarkeit gelten auf Desktop
und Mobilgeräten gleich; Standardansichten bleiben bis zur ersten Speicherung erhalten.
Verknüpfte Werte sind als aktuell gekennzeichnet. Leere, nicht passende, unlesbare
und eingeschränkte Werte sind getrennte Zustände; 0/Nein werden nicht als leer behandelt.

Die Header-Suche steht neben **Schnell verlassen**; der Verlassen-Knopf bleibt in
Tastaturreihenfolge zuerst nach dem Skip-Link. Lokale Filterformulare schließen
nur ihre eigenen Suchparameter ein. Während einer HTMX-Antwort neu eingegebene
Filterwerte bleiben erhalten. Die Fallsuche wartet auf abgeschlossene IME-Eingaben.
Schnellaktionen verwenden serverseitig freigegebene Links. Pins und Sortiermodus
sind browserlokal je Konto/Einrichtung; automatische Reihenfolge ändert sich erst
beim Seitenaufruf, bewusste Änderungen sofort mit Fokuserhalt. Pin-Schalter sind
44 px groß und behalten ihren zugänglichen Namen bei geändertem `aria-pressed`.

Sammelauswahl gilt nur auf der aktuellen Seite und wird bei Filter-/Seitenwechsel
verworfen. Sie bleibt außerhalb der Filter-GET-Formulare. Vor Ausführung zeigt die
Bestätigung Wirkung und Ausschlüsse je Eintrag; danach erscheinen echte Einzelresultate
mit Rückweg beziehungsweise Link zur Einzelprüfung. Die mobile und Desktop-Auswahl
bezeichnen dieselben Objekte, ohne doppelte Ausführung.
