# ADR-054: Modulschalter je Einrichtung

- **Status:** Accepted
- **Date:** 2026-11-29
- **Deciders:** Tobias Nix für den Beschluss in #2788
- **Refs:** #2788, #2789, #2790, #2791, #2792, #2793, #2794, #2795, #2796, #2807

## Context

Einrichtungen arbeiten verschieden: Ein Awareness-Team dokumentiert anonym und ohne Fälle, eine Beratungsstelle führt Personen, Fälle und Aufgaben. Bisher sahen alle Einrichtungen alle Arbeitsbereiche. Die Klammer #2788 legt fest, dass eine Einrichtung Bereiche ein- und ausschalten kann, ohne dass Daten verloren gehen und ohne dass Rechte oder Fristen anders wirken.

## Decision

**Registry und Verbund.** Die Registry `core.modules` ordnet jedem Modul ein Feld in den Einrichtungseinstellungen und optional ein Elternmodul zu. Ein Modul ist wirksam, wenn es selbst und alle Vorfahren eingeschaltet sind. Die Module sind Personen, Fälle (Eltern: Personen), Episoden und Wirkungsziele (Eltern: Fälle), Aufgaben, Dateien und Übergabe, dazu Zeitbudget (Eltern: Fälle). Personen ist damit ein Verbundschalter: ohne Personen auch keine Fälle, Episoden, Wirkungsziele und kein Zeitbudget. In den Einstellungen stehen Kinder eingerückt und sind gesperrt, solange ein Elternmodul aus ist; ihr gespeicherter Wert bleibt erhalten.

**Vorgaben.** Alle Module außer Zeitbudget sind ab Werk eingeschaltet, auch für bestehende Einrichtungen (Datenbank-Vorgabe der neuen Felder). Zeitbudget ist ab Werk aus. Ohne Einstellungsdatensatz gelten die Vorgaben.

**Aus heißt 404.** Modulgebundene Adressen bleiben registriert und antworten bei ausgeschaltetem Modul mit 404; Rollenrechte gelten zusätzlich. Navigation, mobile Leiste, „Neu erstellen“, Startseiten-Bausteine, Schnellvorlagen, gespeicherte Filter, Zähler, Suche und Statistik blenden den Bereich aus. Berichte eines ausgeschalteten Moduls sind nicht auswählbar und nicht exportierbar. Die Übergabe ist eine eigene Seite unter `/handover/` und folgt derselben Regel; alte Links mit `?view=uebergabe` führen bei ausgeschaltetem Modul in den Zeitstrom. Ausnahme sind die öffentlichen Offline-Gerüste ohne Daten, die der Service Worker ohne Anmeldedaten vorlädt; so installiert sich die App auch, wenn ein Modul wie Aufgaben ausgeschaltet ist.

**Schreibwege fail-closed.** Die Services lesen den Schalter selbst und verlassen sich nicht auf die Oberfläche, auch beim Anlegen von Personen, Fällen, Episoden, Wirkungszielen, Meilensteinen und Aufgaben. Uploads werden bei ausgeschaltetem Modul Dateien abgelehnt. Ein Offline-Eintrag, der ausdrücklich einen Fall nennt, wird bei ausgeschaltetem Modul Fälle beim Abgleich mit 422 abgelehnt statt still ohne Fall gespeichert; für Personen gilt dasselbe (siehe Anonymbetrieb). Der Import-Assistent lehnt bei ausgeschalteten Personen jede Datei ab. Downloads prüfen das Modul Dateien und zusätzlich das Modul des Eigentümers (Person oder Fall).

**Personen aus (Anonymbetrieb).** Das Ausschalten ist nur möglich, wenn kein aktiver Dokumentationstyp eine Mindest-Kontaktstufe verlangt und keine Person ein aktives Hausverbot hat. Solange das Modul aus ist, verhindert das Modell, dass ein Typ mit Mindeststufe aktiviert wird. Neue Kontakte und Aufgaben werden ohne Person gespeichert. Ein Offline-Eintrag, der ausdrücklich eine Person nennt, wird beim Abgleich abgelehnt statt still von ihr gelöst. Kontakte und Aufgaben mit Personenbezug sind bis zum Wiedereinschalten in Zeitstrom, Ereignisliste, Detailansicht, Suche und Übergabe ausgeblendet. Die Ereignis-CSV der Statistik behält alle Zeilen und leert nur die Personenspalten, damit ihre Summe zur Kennzahl „Gesamtkontakte“ passt.

**Betroffenenrechte.** Leitung und Anwendungsbetreuung erreichen gespeicherte Personen unter **Datenschutz → Betroffenenrechte** (`/privacy/data-subject-rights/`). Dort stehen Auskunft, Datenexport, Berichtigung, Löschantrag, Einschränkung und Legal Hold bereit, für die Anwendungsbetreuung auch Wiederherstellen und Anonymisieren aus dem Papierkorb. Arbeitsrollen erhalten auf diesen Aktionen 404.

**Offline und Live-Abgleich.** Das Einrichtungs-Bundle trägt die wirksamen Module, sein ETag ändert sich beim Umschalten. Der Seiten-Scope des Zeitstrom-Abgleichs ist an alle wirksamen Module gebunden; jeder Schalterwechsel lädt offene Zeitstrom-Seiten neu. Bei ausgeschaltetem Modul Personen antwortet das Personen-Bundle mit 404 und einer Kennzeichnung; das Gerät löscht dabei nichts, lokal gespeicherte Daten bleiben verschlüsselt bis zu ihrem regulären Ablauf.

**Personenliste.** Personenliste, Personensuche und Personenauswahl sortieren Pseudonyme online nach der eigenen ICU-Kollation `de_natural` (deutsche Wörterbuchfolge, Zahlen nach ihrem Wert), nicht nach der Standardkollation der Datenbank; das Gerät sortiert mit `Intl.Collator("de", {numeric: true})` gleich und fällt bei Gleichstand auf den Codepunktvergleich und die ID zurück. So zeigen Online- und Offline-Liste dieselbe Reihenfolge.

**Audit und Rechte.** Nur die Anwendungsbetreuung schaltet, mit erneuter Anmeldung. Das Audit hält Alt- und Neuwert jedes Schalters fest.

## Consequences

- Abschalten löscht nichts. Aufbewahrung, Anonymisierung, Legal Holds, Schlüsselrotation, Datenauskunft, Einrichtungsexport und Backup laufen für den Bestand weiter. Nach dem Wiedereinschalten sind Daten und gespeicherte Untermodul-Einstellungen wieder da.
- Änderungen, die für das Ausschalten der Personen nötig waren (deaktivierte Typen, entfernte Mindeststufen), kehren beim Wiedereinschalten nicht von selbst zurück.
- Ist das Modul Dateien oder das Modul des Datensatzes aus, gibt die Anwendung eine Datei auch für eine Auskunft nicht heraus; die Anwendungsbetreuung schaltet das Modul dafür vorübergehend ein.
- Jede neue Route eines Moduls braucht die Modulprüfung. Ein Wächter fragt jede Modulroute mit ausgeschaltetem Modul ab und kennt die begründeten Ausnahmen (Betroffenenrechte, Legal Hold, Papierkorb-Wege, öffentliche Offline-Gerüste); ein neues Modul mit eigenen Routen braucht dort eine Zeile.
- Bekannte Grenze: Wechselt bei ausgeschaltetem Modul Dateien der Dokumentationstyp eines Datensatzes mit Dateien, bleiben die Dateimarker erhalten, stehen aber unter Feldern, die der neue Typ nicht kennt. Nach dem Wiedereinschalten erscheinen sie als verwaiste Felder; keine Datei geht verloren.

## Alternatives considered

- **Dateien nur zeigen, wenn Dateien vorhanden sind:** verworfen (E-1 in #2788). Dateien sind ein Schalter wie die anderen Module.
- **Personen als einzelner Schalter ohne Verbund:** verworfen (E-3 in #2788). Fälle, Episoden und Wirkungsziele setzen eine Person voraus.
- **Adressen beim Ausschalten entfernen:** verworfen (in #2788). Registrierte Adressen mit 404 halten Links, Rechteprüfung und Wiedereinschalten einfach.

## Nachtrag 2026-12-06: Englische Datenschutzadressen (#3194)

Der Absatz „Betroffenenrechte“ legte bei der Annahme fest: „Das Präfix `/datenschutz/` bleibt deutsch wie die übrigen Datenschutzadressen.“ Diese Festlegung ist durch #3194 überholt: Alle Adressen sind englisch, auch die Datenschutzadressen (`/privacy/`, `/gdpr/`), und die früheren deutschen Adressen leiten nicht weiter. Bei der Umstellung am 2026-12-03 wurden im Absatz nur die Pfade ersetzt (`/datenschutz/betroffenenrechte/` durch `/privacy/data-subject-rights/`); der dadurch widersprüchliche Satz ist gestrichen. Der Wächter [`test_architecture_guards_url_paths.py`](../../src/tests/test_architecture_guards_url_paths.py) lehnt bekannte deutsche Pfadsegmente ab.

## Nachtrag 2026-12-10: Alte Übergabe-Links antworten mit 404 (#3232)

Der Satz im Absatz „Aus heißt 404“, dass alte Links mit `?view=uebergabe` bei ausgeschaltetem Modul in den Zeitstrom führen, ist durch den [Nachtrag 2026-12-10 in ADR-055](055-englische-url-pfade-ohne-weiterleitungen.md#nachtrag-2026-12-10-zwei-alte-linkformen-antworten-mit-404-3232) aufgehoben. Diese Links auf `/` und `/timeline/` antworten mit 404, ob das Modul eingeschaltet ist oder nicht.
