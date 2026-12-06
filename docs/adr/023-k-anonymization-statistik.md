# ADR-023: K-Anonymisierung fuer externe Statistik

- **Status:** Accepted
- **Date:** 2026-05-28
- **Deciders:** Tobias Nix
- **Refs:** #535

## Context

Anlaufstelle erzeugt unter `/statistics/external/` Berichte fuer Foerdermittelgeber, Kommunen und andere externe Stellen. Diese Berichte aggregieren Klient-Daten ueber Zeitraeume — z.B. „Unterschiedliche Personen", „Nach Dokumentationstyp", „Nach Altersgruppe". Auch nach Aggregation bleibt ein **Re-Identifikationsrisiko**, wenn ein Aequivalenzklasse-Bucket sehr klein wird:

- In einer kleinen Beratungsstelle kann „Anzahl Personen 65+ in Q2" gleich `1` sein. Ein externer Empfaenger, der die Einrichtung kennt, kann diese Person mit hoher Wahrscheinlichkeit identifizieren.
- Dokumentationstypen mit niedriger Frequenz (Spezialberatungen, seltene Themen) haben dasselbe Problem.
- Der externe Bericht enthaelt absichtlich keinen Pseudonym-Bezug — aber rohe Counts unter dem Pseudonymitaets-Schutz verraten unter Umstaenden mehr als gewollt.

DSGVO Art. 5(1)(c) (Datenminimierung) und das Verarbeitungs-Verzeichnis fuer die externe Statistik verlangen, dass „Empfaenger sehen nicht mehr, als zur Zweckerfuellung noetig". Eine Schwelle, unterhalb derer Aggregate **unterdrueckt** statt veroeffentlicht werden, ist die uebliche Antwort.

Die Schwellenwahl ist eher Policy als Architektur — die *Entscheidung fuer ein bestimmtes Verfahren und einen bestimmten Default-Wert* hat aber direkte Code-Konsequenzen (Modell-Flags, Generalisierungs-Regeln, Bucket-Counts) und gehoert deshalb in eine ADR.

## Decision

Anlaufstelle implementiert **k-Anonymisierung mit Default-Schwelle `k=5`** in [`src/core/services/compliance/k_anonymization.py`](../../src/core/services/compliance/k_anonymization.py).

- **Schwelle pro Einrichtung konfigurierbar**, Default `k=5`. Settings-Eintrag erlaubt Anpassung; eine Senkung unter `k=3` wird im UI als Risiko markiert.
- **Aequivalenzklasse fuer Klienten:** `(facility, age_cluster, contact_stage)`. `count_clients_in_bucket(facility, age_cluster, contact_stage)` liefert die Bucket-Groesse; `is_k_anonymous(client, k)` prueft die Schwelle vor Generalisierung.
- **Generalisierungs-Regeln** in `k_anonymize_client(client)`:
  - `pseudonym` → `anon-<sha256(pk)[:12]>` (deterministisch, nicht reversibel)
  - `notes` → `""` (Freitext leakt Identitaet)
  - `age_cluster` bleibt (bereits gebucketed)
  - `contact_stage` bleibt (low-cardinality)
  - `is_active` → `False`, `k_anonymized` → `True` (Flag fuer Wiedererkennung in spaeteren Laeufen)
- **Bericht-Aggregate (Statistik-Seite):** Buckets mit `count < k` werden als **„unterdrueckt"** ausgewiesen, **nicht** mit der echten Zahl. Das betrifft die Kennzahlen „Unterschiedliche Personen", „Nach Dokumentationstyp" und „Nach Altersgruppe" in `/statistics/external/` (siehe [`docs/user-guide.md` § Externe Berichte](../user-guide.md)).
- **Datenschutzprofil-Kopf** im Bericht zeigt Einrichtung, Profil (`external`), Zeitraum, `k`-Schwelle und Erzeugungs-Zeitpunkt — damit der Empfaenger nachvollziehen kann, unter welcher Aggregations-Politik die Zahlen entstanden sind.
- **Trennung von `Client.anonymize`:** `k_anonymize_client` ist *additiv* — sie aendert nur das Client-Record. Kaskadierende Loeschungen in Cases/Episodes/WorkItems bleiben Sache von `Client.anonymize` (Retention-Pipeline, [ADR-021](021-retention-modell.md)). *(Update 2026-06-14: Der Retention-Bridge-Layer ruft die Freitext-Kaskade seit #1094 auch im K-Anon-Pfad auf — siehe Abschnitt „Update" unten. Die Primitive selbst bleibt client-only.)*

## Consequences

- **+** Re-Identifikation ueber kleine Buckets wird im externen Bericht systematisch verhindert. Empfaenger sieht „unterdrueckt" statt „1".
- **+** Schwellenwahl ist im Einrichtungs-Setting transparent dokumentiert und im Bericht-Kopf sichtbar — keine versteckte Policy.
- **+** Generalisierungs-Regeln sind deterministisch — wiederholte k-Anonymisierung desselben Records liefert denselben Bucket, was Statistik-Snapshots ueber Zeitraeume vergleichbar haelt.
- **+** Trennung zu `Client.anonymize` (Retention) macht beide Pfade einzeln testbar und vermeidet implizite Kaskaden.
- **−** `k=5` ist ein Kompromiss — kleinere Einrichtungen werden ueberproportional oft „unterdrueckt"-Eintraege sehen, was die Aussagekraft des externen Berichts schwaecht.
- **−** Das Modell schuetzt nicht gegen **Kombinations-Angriffe ueber mehrere Berichte** (Differenzbildung zwischen Quartalen). Echte Differential Privacy waere robuster, aber deutlich aufwendiger.
- **−** `notes` werden bei Generalisierung geleert — ein qualitativ wertvolles Freitextfeld geht im k-anonymisierten Bestand verloren. Akzeptiert: Freitext ist die hoechste Leak-Quelle.
- **−** Schwellenwahl muss bei jedem neuen Bericht-Aggregat mitgedacht werden; reine Code-Erweiterungen ohne Bewusstsein fuer k waeren ein Compliance-Regress.

## Alternatives considered

- **`k=3`** — feiner aufgeloest, mehr verwertbare Zahlen. Verworfen als Default: liegt unter der ueblichen Empfehlung fuer kleine Datensets im Sozialbereich; lokal aber konfigurierbar.
- **Vollstaendige Suppression jeglicher Counts < 10** — robuster, aber zerstoert die Aussagekraft des Berichts fast komplett. Verworfen.
- **Reine Pseudonym-Loeschung ohne Bucket-Suppression** — adressiert nur den direkten Klar-Identifier, nicht die Inferenz ueber Bucket-Groesse. Verworfen, weil das genau das Problem ist, das die externe Statistik aufwirft.
- **Differential Privacy mit Rauschen.** Vertagt: brauchen Library (z.B. `python-dp` / Google DP), neue Hyperparameter (Epsilon-Budget) und ein Bedrohungs-Modell-Update. Fuer die Zielgruppe (kleine Traeger, externer Bericht 1–4× pro Jahr) ist der Aufwand aktuell nicht im Verhaeltnis zum Schutzgewinn.
- **K-Anonymisierung erst beim Bericht-Rendering, nicht im Datensatz.** Wird parallel genutzt — die Berichts-Suppression rendert nur die Aggregate. Die `k_anonymize_client`-Funktion ist zusaetzlich ein Werkzeug fuer die Retention-Pipeline ([ADR-021](021-retention-modell.md)), wenn ein Klient aus der laufenden Statistik entfernt, aber im Aggregat erhalten bleiben soll.

## Update 2026-06-14: Retention-Kaskade auch im K-Anon-Pfad (Refs #1094)

Die oben beschriebene Trennung galt fuer den urspruenglichen Stand: Die Freitext-Kaskade auf Faelle/Episoden/Aufgaben (`core_case`/`core_episode`/`core_workitem`) war allein `Client.anonymize` (Hard-Pfad) vorbehalten, waehrend der K-Anon-Retention-Pfad nur die client-only-Primitive `k_anonymize_client` aufrief — Klienten-PII in jenen Freitexten blieb stehen.

Mit #1094 ergaenzt der Retention-Bridge-Layer ([`src/core/retention/anonymization.py`](../../src/core/retention/anonymization.py)) im `use_k_anon`-Zweig zusaetzlich `_redact_cases_and_episodes` + `_redact_workitems` (dieselben Helfer wie der Hard-Pfad). **Beide Retention-Pfade tilgen damit jetzt denselben Fall-/Episoden-/Aufgaben-Freitext.** Die Primitive `k_anonymize_client` bleibt bewusst client-only — die Kaskade liegt im Bridge-Layer, nicht in der Primitive. Die Berichts-Suppression (Aggregat-Buckets `< k`) ist davon unberuehrt.

## Update 2026-07-11: Geltungsbereich der Aggregat-Suppression + Retention-Default (Refs #1311)

Die urspruengliche Entscheidung nannte als Suppression-Ort den externen Bericht (`/statistics/external/`). Inzwischen zieht die Small-Cell-Suppression ueber **alle extern zirkulierenden Artefakte**, waehrend zwei einrichtungs-interne Pfade sie **bewusst nicht** anwenden. Der Geltungsbereich ist **artefakt-**, nicht rollenbasiert:

- **Suppression aktiv:** On-Screen-External-Report (HTML **und** `?format=json`), Jugendamt-PDF / „Beispiel-Sachbericht" (#1278), Halbjahres-Sachbericht-PDF im Standard-(externen-)Modus (Review R4); Randsummen `< k` unterdruecken sich selbst (Review R14). Die Suppression-Logik liegt als **Single Source of Truth** in [`external_report.py`](../../src/core/reporting/external_report.py) (`_suppress_small` / `_suppress_stage_dict` / `_apply_secondary_suppression`) und wird von drei form-spezifischen Wrappern (`build_external_report`, `suppress_jugendamt_stats`, `suppress_report_stats`) genutzt — kein Copy-Paste.
- **Suppression bewusst NICHT aktiv:** internes Statistik-Dashboard (`StatisticsView` → `get_statistics_hybrid`) und Trend-JSON-API (`ChartDataView` → `get_statistics_trend`). Beide sind Lead/Admin-intern; unter Row Level Security haben diese Rollen ohnehin Zeilen-Zugriff auf dieselben Rohdaten → kein Privacy-Gewinn, nur Usability-Kosten. Die Schutzgrenze ist der **Zweck** des Artefakts (externe Weitergabe vs. interne Steuerung), nicht die betrachtende Rolle.
- **Client-Level-Retention-k-Anon** (`Settings.retention_use_k_anonymization`) bleibt per **Default AUS**: Hard-Delete ist die staerkere, fail-safe Voreinstellung; K-Anon ist ein bewusstes Opt-in-Retention-Trade-off (mit N5-Fail-Safe im Bridge-Layer, der unterbesetzte Buckets auf Hard-Delete zuruecknimmt). Eine Default-Aenderung waere ein Compliance-Regress.

Detaillierte Begruendung + Test-Verweise: [`docs/security-notes.md` § K-Anonymitaet … / Geltungsbereich der Suppression](../security-notes.md).

## Update 2026-08-03: Bridge und Hard-Pfad tilgen nachweislich dasselbe (Refs #1750, #1756)

Das Update vom 2026-06-14 hielt fest, dass die Bridge die Fall-/Episoden-/Aufgaben-Kaskade mitfaehrt. Das war zum damaligen Stand richtig, blieb danach aber **nicht** richtig: die nach #1094 in den Hard-Pfad aufgenommenen Redaktions-Helfer (#1067, #1089, #1090, #1091) wurden in der Bridge nie nachgezogen. Ein per K-Anonymisierung „anonymisierter" Klient behielt dadurch Klartext in `EventHistory.data_before`/`data_after`, in `DeletionRequest.reason` und in `Activity.summary` — Art.-17-relevant, weil die Anwendung die Tilgung selbst zusichert.

Der Befund ist geschlossen, und die Formulierung „beide Pfade tilgen dasselbe" ist jetzt **test-gepinnt** statt behauptet:

- Die Bridge faehrt die **vollstaendige** Redaktionskaskade des Hard-Pfads.
- Ein **ableitungsbasierter** Architektur-Guard (`TestKAnonBridgeRedactionParity` in [`test_architecture_guards_services.py`](../../src/tests/test_architecture_guards_services.py)) liest die Helfer-Menge per AST aus `anonymize_client` und verlangt, dass die Bridge jeden davon aufruft. Ein **neuer** Helfer im Hard-Pfad reisst den Test, bis er in der Bridge landet oder begruendet ausgenommen wird — genau die Drift, die den Befund erzeugt hat, kann sich nicht wiederholen.
- Zwei bewusste Ausnahmen sind im Guard hinterlegt: `_redact_live_events` (die Eintrittsbedingung der Bridge garantiert `active_events == 0`) und `_redact_client_identity` (`k_anonymize_client` redigiert die Client-Zeile selbst; `_redact_client_identity` wuerde zusaetzlich `age_cluster` loeschen und damit den Quasi-Identifikator zerstoeren, auf dem die k-Anonymitaet beruht).
- Zusaetzlich sweept [`test_pii_residue_sweep.py`](../../src/tests/test_pii_residue_sweep.py) den k-anonymisierten Pfad auf PII-Residuen und pinnt die Attachment-Loeschung als Invariante.

Ebenfalls nachgezogen: **Sperrvermerke (Legal Hold) blockieren jetzt beide Bulk-Einstiege.** Die Bridge `anonymize_clients` uebersprang Klienten mit aktivem Hold bislang nicht (der Trash-Expiry-Pfad tat es seit #1066 schon); beide nutzen jetzt denselben Filter, der Ausschluss greift **vor** der Pfadwahl und gilt damit fuer Hard- wie K-Anon-Zweig. Fuer die k-Anonymitaet bleibt ein uebersprungener Klient regulaeres Mitglied seiner Aequivalenzklasse — die Zeile existiert mit echten Quasi-Identifikatoren weiter, ein Abzug wuerde das effektive k grundlos druecken (dieselbe Begruendung wie bei `count_clients_in_bucket`, #1442).

## References

- [`src/core/services/compliance/k_anonymization.py`](../../src/core/services/compliance/k_anonymization.py) — `k_anonymize_client`, `is_k_anonymous`, `count_clients_in_bucket`
- [`src/core/migrations/0049_k_anonymization.py`](../../src/core/migrations/0049_k_anonymization.py) — `k_anonymized`-Flag
- [`docs/user-guide.md` § Datenschutzfreundliche externe Berichte](../user-guide.md)
- [ADR-013](013-dsgvo-art16-no-selfservice.md) — DSGVO Art. 16 (warum es kein Self-Service-Korrekturschluss zur Anonymisierung gibt)
- [ADR-021](021-retention-modell.md) — Retention-Modell (orchestriert die Anonymisierungs-Faelle)
- Issue #535 — k-Anonymisierung

## Nachtrag (2026-10-06): Mindestwert und Warnung bei kleinem k, Laufzeit-Invariante, heutige Funktionsnamen (Refs #2499)

Die Decision und das Update 2026-07-11 beschreiben einige Punkte ungenau oder veraltet. Der Ist-Stand:

- **Mindestwert 2, Warnung unter 3.** `Settings.k_anonymity_threshold` ist ein `PositiveIntegerField(default=5)` mit `MinValueValidator(K_ANONYMITY_MIN)`, `K_ANONYMITY_MIN = 2` ([`models/settings.py`](../../src/core/models/settings.py)). `k = 1` (praktisch keine Unterdrückung: `_below_threshold` unterdrückt nur `value is None or value < threshold`) und `k = 0` weisen die Einstellungsseite und `full_clean` ab. Liegt der Wert unter 3 (`K_ANONYMITY_WARN_BELOW`), zeigen die Einstellungsseite ([`forms/facility_settings.py`](../../src/core/forms/facility_settings.py), `setting_warnings`), der externe Bericht und die Berichtsvorschau einen Risikohinweis (`k_threshold_warning`, [`external_report.py`](../../src/core/reporting/external_report.py)): Gruppen ab zwei Datensätzen werden veröffentlicht, Personen in kleinen Gruppen können wiedererkennbar sein. Das Speichern von `k = 2` bleibt erlaubt; wer es wählt, verantwortet das Risiko.
  - Ein gespeicherter Wert unter 2 ist entweder ein Wert, der vor Einführung des Validators gespeichert wurde (die Migration ändert keine Daten), oder stammt aus einem Schreibweg ohne Validierung. Das Formular nimmt erst ab 2 an; der gespeicherte kleinere Wert rechnet aber weiter (`effective_k_threshold`): `k = 1` bleibt wirksam, `k = 0` würde nichts unterdrücken und wird durch den Standard `DEFAULT_K_THRESHOLD = 5` ersetzt. `_get_threshold` schreibt in beiden Fällen eine Log-Warnung, die Einstellungsseite nennt den gespeicherten Wert samt dem Rechenwert. Der Risikohinweis richtet sich nach dem **Rechenwert**: Jeder wirksame Wert unter 3 – also auch ein gespeichertes `k = 1` – erzeugt ihn auf der Einstellungsseite, im externen Bericht und in der Berichtsvorschau; bei `k = 1` nennt er ausdrücklich, dass keine Zahl unterdrückt wird und auch Einzelfälle veröffentlicht werden.
- **Funktionsnamen:** `_apply_secondary_suppression` und `suppress_jugendamt_stats` aus dem Update 2026-07-11 gibt es nicht mehr. Die Unterdrückung liegt weiter zentral in [`external_report.py`](../../src/core/reporting/external_report.py): `_suppress_small` und `_suppress_stage_dict` für die Zellen, `apply_residual_guard` gegen das Zurückrechnen über Randsummen, `suppress_single_margin`, dazu die Einstiege `build_external_report` für die Karte „Allgemeine Kennzahlen“ und `suppress_sample_report_1_stats` für den Beispiel-Sachbericht. Beide schützen Vorschau und Downloads.
- **Laufzeit-Invariante im Export** (#2069): Jedes Reporting-Backend muss im Export-Ergebnis `summary["k_anonymity_threshold"]` als echte ganze Zahl `>= 1` ausweisen. Sonst brechen Download und Panel mit `SuppressionContractError` ab ([`reporting/export.py`](../../src/core/reporting/export.py)). Die Prüfung erzwingt die **Erklärung**, nicht die Wirkung: Ein Backend, das die Schwelle stempelt und trotzdem kleinere Zellen ausliefert, kommt durch (Docstring der Prüffunktion). Sie lässt auch `k = 1` durch.
- **Bezüge:** Den Export-Vertrag regelt [ADR-038 § 5](038-reporting-plugin-backends.md#5-k-anon-invariante-der-prepare_export-hook) (`prepare_export`-Hook). [ADR-051](051-berichte-konfigurierbarkeit-zielbild.md) hält fest, dass Schwelle und Randsummen-Doktrin zentral bleiben und Berichtsdefinitionen keine eigenen k-Schwellen bekommen. Der einzige Regler bleibt die Einstellung je Einrichtung aus dieser ADR.

## Nachtrag 2026-12-06: Die Adresse `/statistics/external/` gibt es nicht mehr (#3030)

Context, Decision und das Update 2026-07-11 nennen als Ort des externen Berichts `/statistics/external/`. Die Adresse antwortet seit #3030 mit 404; eine Weiterleitung gibt es nicht. Der datenschutzfreundliche Bericht ist die Karte „Allgemeine Kennzahlen“ unter Statistik → Datensatz-Berichte ([`general_key_figures.py`](../../src/core/reporting/backends/general_key_figures.py)). Vorschau und Downloads verwenden die mit `build_external_report` geschützten Zahlen. Schwelle und Unterdrückung gelten unverändert wie in dieser ADR und im Nachtrag 2026-10-06 beschrieben.
