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
  - Abfrageparameter prüft der Wächter nicht. Zwei Kompatibilitätswege für ältere Links mit Abfrageparametern bestehen weiter: Ein Aufruf von `/` mit Zeitstrom-Filtern führt auf `/timeline/` mit denselben Filtern, und `?view=uebergabe` führt auf `/handover/` ([`dashboard.py`](../../src/core/views/dashboard.py), `legacy_handover_redirect` in [`zeitstrom.py`](../../src/core/views/zeitstrom.py)).
- Spätere ADR-Nachträge folgen der Regel: [ADR-054, Nachtrag 2026-12-06](054-modulschalter-je-einrichtung.md) zu den englischen Datenschutzadressen und [ADR-023, Nachtrag 2026-12-06](023-k-anonymization-statistik.md) zur entfernten Adresse `/statistics/external/`.

## Alternatives considered

- **Nur neue Pfade englisch:** verworfen. Der Bestand bliebe auf Dauer gemischt, und jeder Umzug eines Bereichs würde die Frage neu stellen.
- **Alte Pfade weiterleiten:** verworfen. Ohne Installationen auf Vor-1.0-Ständen gibt es niemanden, der die alten Adressen braucht; die Weiterleitungen müssten trotzdem gepflegt und getestet werden.

## References

- [`src/core/urls/`](../../src/core/urls/) — URL-Konfiguration
- [Doku-Konventionen](../README.md#konventionen) — keine Installationen auf Vor-1.0-Ständen
