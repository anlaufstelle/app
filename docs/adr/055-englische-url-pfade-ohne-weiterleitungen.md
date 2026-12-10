# ADR-055: Englische URL-Pfade ohne Weiterleitungen

- **Status:** Accepted
- **Date:** 2026-12-03
- **Deciders:** Tobias Nix für den Entscheid in #3194
- **Refs:** #3194, #3030, #2994, #1548

## Context

Die Anwendung mischte englische und deutsche Pfade. Neben `/cases/`, `/clients/` und `/knowledge/` standen `/verwaltung/…`, `/datenschutz/…`, `/hilfe/`, `/notizen/`, `/dsgvo/` und deutsche Unterpfade wie `neu/`, `bearbeiten/` oder `papierkorb/`. Englische Namen waren nur für neue Pfade vorgesehen, der Bestand blieb gemischt. Anlass für die Entscheidung war die Frage nach dem Pfad der Wissensdatenbank (#2994).

Frühere Umzüge hatten alte Adressen teils weitergeleitet. #3030 hat diese Weiterleitungen entfernt, etwa für `/uebergabe/`, `/wissen/` und `/statistics/external/`.

## Decision

1. **Alle Pfade und URLs sind englisch.** Das gilt für neue Pfade und für den Bestand, auch für Datenschutz-, Hilfe- und DSGVO-Adressen (`/privacy/`, `/gdpr/`, `/help/clients/`) und für die Rechtstextseiten der Demo (`/imprint/`, `/privacy-policy/`). Hilfe-Slugs, Hilfe-Anker und die Schlüssel der DSGVO-Dokumente sind ebenfalls englisch (`/gdpr/deletion-concept/`). Die Oberfläche bleibt deutsch und wird übersetzt; ein Pfad ist ein technischer Bezeichner.
2. **Alte deutsche Pfade leiten nicht weiter.** Sie antworten mit 404.
3. **Erlaubte Zeichen** in festen Pfadsegmenten sind `a-z`, `0-9`, `.`, `-` und `_`, in Hilfe-Slugs, Hilfe-Ankern und DSGVO-Dokumentschlüsseln `a-z`, `0-9` und `-`.

Begründung: Es gibt keine Installationen auf Ständen vor 1.0, deren Lesezeichen, Verweise oder Altdaten eine Weiterleitung bräuchten ([Doku-Konventionen](../README.md#konventionen)). Jede Weiterleitung müsste dauerhaft gepflegt und getestet werden und hielte die alten Namen in der URL-Konfiguration fest.

## Consequences

- Zwei Wächter halten die Regel fest. [`test_architecture_guards_url_paths.py`](../../src/tests/test_architecture_guards_url_paths.py) durchläuft die gesamte URL-Konfiguration einschließlich der Admin-Seite und lehnt jedes feste Segment ab, das auf der Liste früherer deutscher Segmente (`GERMAN_SEGMENTS`) steht oder andere Zeichen enthält. Dieselbe Prüfung gilt für Hilfe-Slugs, Hilfe-Anker und DSGVO-Dokumentschlüssel (`GERMAN_URL_VALUES`). [`test_removed_legacy_routes.py`](../../src/tests/test_removed_legacy_routes.py) prüft für jede frühere deutsche Adresse, dass sie 404 liefert und ihre englische Nachfolgerin auf dieselbe Route führt.
- Externe Links und Lesezeichen auf alte Pfade müssen Betreiber selbst umstellen; das Release 0.99.13 nennt das als Betreiber-Aktion im [CHANGELOG](../../CHANGELOG.md).
- Ausnahmen und Grenzen, wie sie der Code heute kennt:
  - `_` ist in festen Segmenten nur erlaubt, weil die Admin-Seite von Django `password_change` mitbringt.
  - Routennamen (`name=`) und Viewklassen gehören nicht zum Pfad und sind teils deutsch geblieben, etwa `core:datenschutz_uebersicht` oder `core:zeitstrom_feed_partial`. Ihre Umstellung gehört zur Umstellung der Codesprache (#1548).
  - Die heruntergeladenen DSGVO-Dokumente behalten ihre deutschen Dateinamen (etwa `verarbeitungsverzeichnis.md`); nur die Adresse ist englisch.
  - Werte in Platzhaltern prüft der Wächter nur für Hilfe-Slugs, Hilfe-Anker und DSGVO-Dokumentschlüssel. Kennungen, Slugs aus der Konfiguration einer Einrichtung und die Namen der mitgelieferten Katalogpakete (`/config/packages/catalog/beratungsstelle/`) erfasst er nicht.
  - Abfrageparameter prüft der Wächter nicht. Mit 404 antworten nur die zwei Linkformen aus dem [Nachtrag 2026-12-10](#nachtrag-2026-12-10-zwei-alte-linkformen-antworten-mit-404-3232). Andere Seiten nehmen ihre Parameter weiter an, auch alte Werte wie `?view=berichte` und `?period=…` unter `/statistics/` oder `?due=week` unter `/workitems/`.
- Spätere ADR-Nachträge folgen der Regel: [ADR-054, Nachtrag 2026-12-06](054-modulschalter-je-einrichtung.md) zu den englischen Datenschutzadressen und [ADR-023, Nachtrag 2026-12-06](023-k-anonymization-statistik.md) zur entfernten Adresse `/statistics/external/`.

## Alternatives considered

- **Nur neue Pfade englisch:** verworfen. Der Bestand bliebe auf Dauer gemischt, und jeder Umzug eines Bereichs würde die Frage neu stellen.
- **Alte Pfade weiterleiten:** verworfen. Ohne Installationen auf Vor-1.0-Ständen gibt es niemanden, der die alten Adressen braucht; die Weiterleitungen müssten trotzdem gepflegt und getestet werden.

## References

- [`src/core/urls/`](../../src/core/urls/) — URL-Konfiguration
- [Doku-Konventionen](../README.md#konventionen) — keine Installationen auf Vor-1.0-Ständen

## Nachtrag 2026-12-10: Zwei alte Linkformen antworten mit 404 (#3232)

Nach der Annahme leiteten noch zwei alte Linkformen weiter. Der Maintainer hat am 09.12.2026 entschieden, dass auch diese beiden ohne Weiterleitung mit 404 antworten:

- `/` mit einem der Zeitstrom-Filterschlüssel `date`, `time_filter`, `type`, `doc_type` oder `view` (darunter `?view=uebergabe`) antwortet angemeldeten Konten jeder Rolle mit 404, gleich welcher Wert folgt. `/` ohne diese Schlüssel bleibt die Startseite.
- `/timeline/?view=uebergabe` antwortet angemeldeten Konten jeder Rolle mit 404. Die Übergabe liegt unter `/handover/`.

Beide Regeln stehen in [`zeitstrom_filters.py`](../../src/core/services/zeitstrom_filters.py) (`is_retired_home_query`, `is_retired_timeline_query`); [`test_zeitstrom.py`](../../src/tests/test_zeitstrom.py) prüft sie je Rolle. Der Satz im [ADR-054](054-modulschalter-je-einrichtung.md), dass alte Links mit `?view=uebergabe` bei ausgeschaltetem Modul in den Zeitstrom führen, gilt nicht mehr.

Grenzen:

- Ohne Anmeldung leiten beide Adressen wie jede geschützte Seite zur Anmeldung, das 404 folgt danach. Die alte Form wird dabei nicht in eine neue Adresse übersetzt.
- Steht die Einrichtung oder Abfrage des zweiten Faktors oder ein Passwortwechsel aus, leitet die Anwendung wie bei jeder Seite zuerst dorthin (302). Das 404 erhält erst ein Aufruf nach diesem Schritt.
- Ohne Netzverbindung liefert der Service Worker unter `/` und `/timeline/` die Offline-Chronik, gleich welche Abfrageparameter folgen. Wählt man dort unter `/` einen Filter, schreibt die Ansicht ihn an `/timeline/`.
- `/start/` ist eine eigene Adresse; `date` und `time_filter` gehören dort zum Tagesfenster der Startseite.
