# Performance Budgets (Refs #825)

Diese Budgets sind 95-Perzentil-Antwortzeiten in Millisekunden für einen [Locust](https://locust.io/)-Lauf gegen eine isolierte Testdatenbank mit `seed --scale large`. Im Entwicklungs-Repository prüft ein nächtlicher Lauf (Nightly) sie automatisch: Überschreitet ein Endpunkt sein Budget, endet der Nightly rot und legt ein Issue an. Der Nightly-Workflow und seine Hilfsskripte gibt es nur im Entwicklungs-Repository, der veröffentlichte Quellstand enthält sie nicht. Dort sind die Budgets Referenzwerte für eine eigene Messung.

| Endpoint | Aufruf | Budget (p95) | Begründung |
|---|---|---|---|
| Zeitstrom | `GET /` | **500 ms** | Übersicht über Kontakte und Übergabe |
| Personen-Liste | `GET /clients/` | **500 ms** | Pagination und Zeitpunkt des letzten sichtbaren Kontakts |
| Kontakte-Liste | `GET /events/` | **500 ms** | Rollenbegrenzte Feldfilter und Hausverbots-Schalter — Refs #2825 |
| Fall-Liste | `GET /cases/` | **500 ms** | Select-related auf `client` und `lead_user` |
| WorkItem-Inbox | `GET /workitems/` | **500 ms** | Drei Listen, jeweils auf `WORKITEM_INBOX_CAP` |
| Suche | `GET /search/?q=...` | **500 ms** | seit Refs #827 auf `search_text`-GIN-Index |
| Statistik-Dashboard | `GET /statistics/?zeitraum=letzte30` | **1000 ms** | MV-Hybrid — Refs #544 |
| PDF-Export | `GET /statistics/reports/export/?backend=sample-report-1&format=pdf` | **5000 ms** | WeasyPrint — synchron |
| CSV-Export | `GET /statistics/export/csv/...` | **2000 ms** | Stream, aber alle Events ein Halbjahr |
| Anonymer Kontakt | `POST /events/new/` | **1500 ms** | Formularprüfung, Speicherung und Audit |
| Aufgabenstatus | `POST /partials/workitems/<id>/status/` | **400 ms** | HTMX-Aktualisierung einer Testaufgabe |
| Personensuche im Formular | `GET /partials/clients/autocomplete/?q=Ma` | **750 ms** | Vorschläge im Formular |
| Offline-Personenpaket | `GET /api/v1/offline/bundle/client/<id>/` | **2500 ms** | JSON-Paket für eine Person |

## Lokale Prüfung

Der Nightly startet Gunicorn mit zwei Workern und je zwei Threads. Locust verwendet 25 gleichzeitige Nutzer:innen, startet fünf pro Sekunde und misst zwei Minuten. Zum Wiederholen lokal Gunicorn mit denselben Einstellungen starten und die isolierte Datenbank `anlaufstelle_perf` mit dem Django-Modul `anlaufstelle.settings.e2e` migrieren und befüllen.

```bash
export DJANGO_SETTINGS_MODULE=anlaufstelle.settings.e2e
export E2E_DATABASE_NAME=anlaufstelle_perf PYTHONPATH=src
locust -f locustfile.py --host=http://localhost:8000 --headless \
  --users 25 --spawn-rate 5 --run-time 2m --csv perf
```

Die Zusatzlast erfasst anonyme Kontakte, aktualisiert eigens angelegte Aufgaben und fragt die Personensuche und Offline-Personenpakete ab. Schreibzugriffe laufen nur mit einer Testdatei in `ANLAUFSTELLE_PERF_WRITE_FIXTURE` und gegen eine Loopback-Adresse. Die Testdatei ist eine JSON-Datei mit den Schlüsseln `document_type` und `client`: die ID eines Dokumentationstyps für anonyme Kontakte und die ID einer aktiven Person in der Einrichtung der Seed-Konten. Ohne Testdatei läuft nur das Leseprofil, auch gegen eine Staging-Instanz mit Seed-Daten.


Die Spalte `95%` in `perf_stats.csv` wird mit [`performance-budgets.json`](performance-budgets.json) abgeglichen. Für vergleichbare Messungen Hardware, Datenmenge, Commit-SHA und Profil angeben.

Die Startwerte für die vier neuen Endpunkte verwenden den lokalen Lauf mit 25 Nutzenden und `seed --scale large` vom 29. November 2026. Er maß 1.000 ms für die Kontakterfassung, 150 ms für den Aufgabenstatus, 160 ms für die Formularsuche und 2.000 ms für das Offline-Paket im 95. Perzentil. 590 Aufrufe waren erfolgreich. Im selben lokalen Lauf lagen sechs der bestehenden Lese-Budgets über ihrem Wert. Welche Budgets auf dem Nightly-Runner überschritten werden, stellt dessen erster Lauf fest. Bis dahin bleiben die bisherigen Budgets als Vergleichswerte unverändert stehen. Liegen sie auch dort darüber, endet der Nightly rot; dann wird der Pfad beschleunigt oder das Budget nach [Budget-Updates](#budget-updates) begründet angepasst.

## Budget-Updates

Wenn ein Endpoint dauerhaft über Budget liegt: zuerst Root-Cause klären (N+1, fehlender Index, MV-Drift). Eine Budget-Erhöhung gehört in einen separaten PR mit Begründung im Commit-Body und Update der hier verlinkten Quell-Issues.

Die maschinell auswertbare Form steht in [`performance-budgets.json`](performance-budgets.json) — dort nur diese Tabelle als Map `endpoint → ms` einpflegen.


## Feldfilter: reproduzierbare Messung

Das Werkzeug [`scripts/benchmark_field_filters.py`](../scripts/benchmark_field_filters.py)
läuft ausschließlich mit `SEED_ALLOWED=True` in einer zuvor separat angelegten
Datenbank namens `field_filter_perf`. Es migriert diese Datenbank, lädt `seed --scale large`
und ergänzt in der Hauptstelle 50.000 Kontakte eines Typs, 500 Fälle, 500 Personen,
10.000 weitere Kontakte dieser Personen und 400 Hausverbote mit zulässiger Kontaktstufe.
Wiederholungen ergänzen nur fehlende Benchmark-Datensätze; das Skript löscht keine Daten.
Die fünf Feldarten sind gleichmäßig gemischt, zehn Prozent der geordneten und Auswahlwerte
sind leer (fehlender Schlüssel, `null`, `""` oder `[]`). Von den zusätzlichen Hausverboten
sind jeweils ein Teil inaktiv oder abgelaufen.

Mit den normalen Entwicklungsvariablen für Datenbank und Verschlüsselung:

```bash
POSTGRES_DB=field_filter_perf flock -n /tmp/anlaufstelle-ci.lock \
  python scripts/benchmark_field_filters.py > /tmp/field-filter-benchmark.json
```

Für eine RLS-Messung anschließend dieselbe Datenbank mit einer Anwendungsrolle
(`NOSUPERUSER NOBYPASSRLS`) über die üblichen `POSTGRES_USER`-/`POSTGRES_PASSWORD`-
Variablen verbinden und `--measure-only` anhängen. Dieser Modus überspringt
Migrationen, Seed und `ANALYZE`; die Rolle braucht nur die üblichen Laufzeitrechte.
Die Ausgabe weist Rolle und Bypass-Flags aus. Ein Lauf als Superuser belegt keine
RLS-Performance.

Die JSON-Datei enthält je Szenario `EXPLAIN (ANALYZE, BUFFERS)` für Gesamtzahl und
erste Seite sowie 20 warme, vollständige Django-Aufrufe. Diese lokale Messung enthält
Authentifizierung, Middleware und HTML-Rendering; Netzwerk und konkurrierende Nutzer
sind darin nicht enthalten. Ein Aufruf zum Aufwärmen wird verworfen. Der Hausverbotslauf
misst zusätzlich die vorhandene Python-Auswertung aus `bans.py` gesondert.

Die Locust-Aufgaben `/events/ field filters`, `/events/ active bans`,
`/cases/ field filters`, `/cases/ contact entries`, `/clients/ field filters`,
`/clients/ contact entries` und `/clients/ active bans` sind getrennt benannt.
Die Feldaufgaben werden nur ausgeführt, wenn die Benchmark-Typen in der angemeldeten
Einrichtung vorhanden sind; ein normaler Seed-Lauf erzeugt dadurch keine irreführenden
Messwerte für verworfene Feldparameter. Für die Netzwerk-/Parallelmessung die vorbereitete
Datenbank am lokalen Server verwenden und den oben genannten Locust-Aufruf wiederholen.
Personen- und Fallsuche gehören nicht zu dieser Teilmessung.

### Lokale RLS-Messung vom 17. November 2026

Gemessen wurde Commit `6ea367efc980716632dd272ad1c971b244f43048` mit Python 3.14.10,
PostgreSQL 17.12 und zwei sichtbaren CPUs unter Linux. Die frisch aufgebaute Datenbank
enthielt 112.900 Kontakte; die gemessene Einrichtung davon 70.900 Kontakte, 1.000 Personen
und 550 Fälle. Die Benchmark-Typen umfassten 60.000 Kontakte, 500 Personen und 500 Fälle.
Die Laufzeitrolle hatte weder Superuser- noch RLS-Bypass- oder Schema-Erstellungsrechte.
Ohne Einrichtungskontext waren Kontakte, Personen und Fälle jeweils unsichtbar;
mit Kontext entsprachen ihre Anzahlen der administrativen Gegenprobe.

Beide vollständigen Läufe verwenden unveränderten Anwendungscode, je einen verworfenen
Aufwärmaufruf und 20 gemessene Aufrufe pro Szenario. Der erste Lauf unmittelbar nach
der Vorbereitung überschritt beim Kontakt-Mehrfachfeld das 500-ms-Ziel. Eine anschließende
isolierte Diagnose desselben Szenarios ergab 285,2 ms p95; der vollständige Wiederholungslauf
nach Abschluss der Vorbereitung blieb in allen 17 Szenarien unter 500 ms. Die Ursache
der Schwankung ist nicht nachgewiesen; zwischen den Läufen wurde kein Performance-Fix
eingespielt und das Budget nicht geändert.

| Szenario | Erster Lauf p95 (ms) | Wiederholung p95 (ms) |
|---|---:|---:|
| `contacts_boolean` | 377,3 | 290,3 |
| `contacts_select` | 426,3 | 339,9 |
| `contacts_multiselect` | 566,9 | 474,7 |
| `contacts_number` | 429,6 | 456,6 |
| `contacts_date` | 420,7 | 407,6 |
| `contacts_empty` | 306,9 | 322,5 |
| `contacts_period` | 237,2 | 202,2 |
| `contacts_active_bans` | 214,4 | 213,1 |
| `persons_equality` | 129,2 | 130,2 |
| `persons_range` | 135,6 | 145,0 |
| `persons_contact` | 412,7 | 334,5 |
| `persons_contact_period` | 306,8 | 281,1 |
| `persons_active_bans` | 151,7 | 162,7 |
| `cases_equality` | 56,7 | 56,0 |
| `cases_range` | 56,7 | 62,2 |
| `cases_contact` | 135,9 | 126,2 |
| `cases_contact_period` | 117,5 | 108,5 |

Diese Entwicklungsumgebung verwendet PostgreSQL 17 statt des Projektziels PostgreSQL 18.
Die Messung umfasst weder Netzwerk noch konkurrierende Nutzer und garantiert daher
keine Produktionslatenz; die geringe Reserve beim Mehrfachfeld und die Streuung zwischen
den Läufen bleiben bei einer Messung auf der Zielumgebung zu prüfen.

### Sortierung: Messung und verbleibender Zielnachweis

Der bestehende Benchmark enthält zusätzlich sechs Sortierprofile. Gemessen wurden
die lokalen Commits `5f10517111e7a07052141d76473b57e817504e89` und
`36d6299c4a830ba04a0441072d5a57ec85c6365e` unter denselben Datenmengen und RLS-Grenzen
wie oben, mit Python 3.14.10, PostgreSQL 17.12, zwei sichtbaren CPUs und einem
4-GiB-Speicherlimit. Je Profil folgen auf einen verworfenen Aufwärmaufruf 20 gemessene
Anwendungsaufrufe ohne parallele Testläufe; Netzwerk und konkurrierende Nutzer sind
weiterhin nicht enthalten.

| Sortierprofil | Vor Optimierung p95 (ms) | Nach Optimierung p95 (ms) |
|---|---:|---:|
| `contacts_order_time` | 502,2 | 434,1 |
| `contacts_order_number` | 3115,0 | 561,4 |
| `contacts_order_date` | 3011,9 | 586,0 |
| `contacts_order_person_number` | 5292,6 | 593,2 |
| `persons_order_number` | 363,9 | 303,8 |
| `cases_order_number` | 214,3 | 151,6 |

Die Abfragepläne zeigten vorher bis zu 60.000 wiederholte Zugriffe für dieselben
Sortierquellen und Feldzuordnungen. Die Sortierung verwendet jetzt die vorhandene
Zeile beziehungsweise direkte Verknüpfungen; eine SQL-Unterabfrage prüft die aktuell
zulässigen Typ-/Feldzuordnungen gemeinsam. Bedingungen für Rolle, Einrichtung,
Sichtbarkeit, Verschlüsselung und lebende Bezüge bleiben Teil derselben SQL-Abfrage.
Listen ohne gewählten gespeicherten Filter oder Ansicht berechnen außerdem keinen
unnötigen Vergleichsschnappschuss mehr.

Das 500-ms-Ziel wird in diesem lokalen Lauf bei drei Kontaktsortierungen weiterhin
überschritten. Auch unveränderte Filterprofile streuen hier über das Ziel, etwa
`contacts_date` mit 626,8 ms und `persons_contact` mit 615,3 ms. Es wurde kein Index
ergänzt und kein Budget erhöht. Der Lastnachweis auf PostgreSQL 18 sowie die weitere
Indexentscheidung bleiben in #2825
offen; diese Messung ersetzt den Zielumgebungsnachweis nicht.

### Ladeweg einer gespeicherten Kontaktansicht am 19. November 2026

Gemessen wurde mit der Zeilenisolation und dem synthetischen PostgreSQL-18-Bestand
aus dem folgenden Abschnitt. Der direkte Aufruf und die gespeicherte Ansicht
verwendeten denselben Ja/Nein-Filter, dieselbe Zahlenfeldsortierung und dieselben
Spalten. Auf zwei Aufwärmrunden folgten je Variante 30 gemessene Django-Aufrufe
ohne Netzwerkstrecke. Der gesamte Ladeweg umfasst beide Requests pro Runde.

| Schritt | p95 vorher (ms) | p95 danach (ms) | SQL-Anweisungen vorher → danach (Median) |
|---|---:|---:|---:|
| Ansicht prüfen und weiterleiten | 74,9 | 37,8 | 30 → 20 |
| Liste mit gespeicherter Ansicht öffnen | 430,7 | 453,3 | 77 → 77 |
| Gesamter Ladeweg | 499,1 | 489,2 | 107 → 97 |
| Direkter Listenaufruf | 284,4 | 283,7 | 33 → 33 |

Der Ladeaufruf prüft die gespeicherte Definition und führt zur Liste oder bei
einer veralteten Definition zur Detailseite. Das Aufbauen der Vorschau entfällt
auf diesem Weg. Im Nachlauf lag der vollständige Aufruf mit wenig Reserve unter
500 ms. Die Streuung der unveränderten Listenabfrage ist in beiden Läufen sichtbar.

### PostgreSQL 18 mit aktiver Zeilenisolation am 19. November 2026

Gemessen wurde `2a6e8eb7920ae4284b2dfad68bbfad27557218c0` mit PostgreSQL 18.7,
Python 3.14.10 und `shared_buffers=64MB`. Der Linux-Host (AMD Ryzen 7 PRO 5850U)
stellte acht logische CPUs per Affinität bereit. Die Anwendung lief als
`m61_benchmark_app` ohne Superuser- und RLS-Bypass-Rechte. In der Einrichtung waren
70.900 Kontakte (davon 60.000 vom Benchmark-Typ), 1.000 Personen und 550 Fälle
sichtbar. Die Auswertung fand 135 gültige Hausverbote. Pro Profil folgten auf einen
verworfenen Aufwärmaufruf 20 gemessene Django-Aufrufe. Der Lauf hielt den gemeinsamen
Test-Lock und hatte keine HTTP-Netzwerkstrecke oder konkurrierende Testnutzer.

| Profil | p95 (ms) |
|---|---:|
| `contacts_boolean` | 235,6 |
| `contacts_select` | 262,7 |
| `contacts_multiselect` | 246,0 |
| `contacts_number` | 210,3 |
| `contacts_date` | 243,8 |
| `contacts_exclude_option` | 261,3 |
| `contacts_exclude_type` | 154,2 |
| `contacts_empty` | 197,3 |
| `contacts_period` | 196,1 |
| `contacts_active_bans` | 130,9 |
| `persons_equality` | 112,6 |
| `persons_range` | 114,6 |
| `persons_contact` | 288,2 |
| `persons_contact_period` | 238,3 |
| `persons_active_bans` | **531,0** |
| `cases_equality` | 52,4 |
| `cases_range` | 51,6 |
| `cases_contact` | 110,5 |
| `cases_contact_period` | 95,3 |
| `contacts_order_time` | 209,5 |
| `contacts_order_number` | 218,1 |
| `contacts_order_date` | 268,0 |
| `contacts_order_person_number` | 225,0 |
| `persons_order_number` | 137,6 |
| `cases_order_number` | 63,3 |

Die Pläne stützen vorerst den Verzicht auf zusätzliche JSON-Indizes. Bei Kontakten
zählten Ja/Nein und Mehrfachauswahl per parallelem Tabellenscan in rund 51 ms. Der
Zahlenbereich verwendete einen Bitmap-Scan und zählte in rund 33 ms. Bei Personen
nutzte die Gleichheitsbedingung vorhandene relationale Indizes und zählte in rund 9 ms.
Der Plan für passende Kontakte prüfte die Beziehung über vorhandene Indizes und
brauchte für die erste Seite 171 ms. Bei Fällen zählte der Scan mit Gleichheitsbedingung
in rund 3 ms. GIN kann passende Operatoren für Gleichheit oder Enthaltensein unterstützen.
Die verwendeten Zahlen- und Datumsbereiche brauchen geordnete Ausdrücke. Beide Profile
haben im gemessenen Lauf Reserve zum Budget.

Die Personenliste mit gültigen Hausverboten überschritt das 500-ms-Ziel (Median
474,9 ms). In der Einzelmessung waren es 362,7 ms bis zum Aufbau der Abfrage,
15,9 ms für die Zählung und 63,4 ms für die erste Seite. Die separat gemessene
allgemeine Hausverbotsauswertung dauerte 23,2 ms. Die Zahlen grenzen die weitere
Untersuchung auf die Vorbereitung des Personenfilters ein. Die Regel in `bans.py`
bleibt gemeinsam mit dem Banner.

Ein HTTP-Lauf auf Stand `e643a21` mit fünf `StaffUser` über zwei Minuten auf
derselben Datenbank und RLS-Rolle verwendete zwei Gunicorn-Worker mit je zwei Threads.
Der Locust-CSV-Auszug enthält 285 Aufrufe ohne HTTP-Fehler. Kontakte mit Feldfiltern
lagen bei 300 ms p95, Personen bei 180 ms und Fälle bei 97 ms. Der Hausverbotsfilter
lag bei Kontakten bei 370 ms und bei Personen bei 630 ms. Die kleine Stichprobe von
sechs Aufrufen beim letztgenannten Profil begrenzt die Aussagekraft. Auch unter
HTTP-Last war dies das einzige Listenprofil über dem Budget. Die Suchprofile aus
#2865 bleiben zurückgestellt.

### Hausverbotsfilter der Personenliste nach der Abfrageänderung

Die Abfrage verwendet den vorhandenen Index auf den Dokumentationstyp. Für die
verbleibenden Kontakte prüft eine skalare Unterabfrage im selben SQL-Statement,
ob die zugeordnete Person aktiv und außerhalb des Papierkorbs ist. Im
synthetischen PostgreSQL-18-Bestand lieferten beide Abfragen dieselben 134
Personen. Bei fünf `EXPLAIN (ANALYZE, BUFFERS)`-Läufen sank die mediane SQL-Zeit
für 1.000 Kandidaten von 141 auf 7 ms. Bei 25 Kandidaten lag sie in beiden
Varianten unter 0,3 ms.

Der gezielte HTTP-Nachlauf auf derselben synthetischen Datenbank mit aktiver RLS
verwendete je 55 Sekunden, fünf angemeldete Sitzungen mit einer Sekunde Pause
zwischen Anfragen und zwei Gunicorn-Worker mit je zwei Threads. Auf
`/clients/?active_bans=1` sank der p95 von 790 ms (156 Anfragen) auf 230 ms
(220 Anfragen). Beide Läufe blieben ohne HTTP-Fehler. Das Budget bleibt bei
500 ms. Die Messung stützt den Verzicht auf zusätzliche Indizes.

### Gespeicherte Gesamtansichten

Im selben PostgreSQL-18-Testbestand wurden die drei Listen mit einem Ja/Nein-Filter
und Sortierung nach einem Zahlenfeld aufgerufen. Die gespeicherte Ansicht enthält
zusätzlich die Zahlenfeld-Spalte. Pro Weg folgten auf einen Aufwärmaufruf 20
gemessene Django-Aufrufe. Beim Laden der Ansicht sind der Aufruf zum Wiederherstellen
der Konfiguration, die Weiterleitung und der Listenaufruf in der Zeit enthalten.

| Liste | Direkter Aufruf p95 (ms) | Laden der gespeicherten Ansicht p95 (ms) |
|---|---:|---:|
| Kontakte | 247,1 | 504,3 |
| Personen | 133,7 | 261,3 |
| Fälle | 69,2 | 187,1 |

Der vollständige Ladeweg der Kontaktansicht lag in diesem Lauf knapp über 500 ms.
Der direkte Listenaufruf hatte 253 ms Reserve zum Budget.

### Feldfilter und Sortierung am 22. November 2026

Auf Stand `e5513c10184877f2fcdd4700940298ba69732e59` und nach der Abfrageänderung
blieben alle 27 warmen Listenprofile unter 500 ms p95. Der passende Kontakt in der
Personenliste sank von 399,6 auf 189,6 ms (20. November: 544,1 ms). Die Datumssortierung
der Kontakte lag in den beiden Läufen bei 361,2 und 426,0 ms (20. November: 534,7 ms).
Vorheriger Lauf und Suchprofile #2825

Die Messung lief mit Python 3.14.6 auf einem AMD Ryzen 7 PRO 5850U mit zwölf
für die Anwendung verfügbaren logischen CPUs. Der PostgreSQL-18.7-Container hatte
vier CPUs, 3 GiB RAM, `shared_buffers=64MB`, `work_mem=4MB` und höchstens zwei
parallele Worker pro Gather. Im Mandanten der Laufzeitrolle ohne Superuser- und
RLS-Bypass-Rechte waren 70.900 Kontakte (60.000 vom Benchmark-Typ), 1.000 Personen,
550 Fälle und 135 gültige Hausverbote sichtbar.

Je Profil liefen unter dem gemeinsamen Test-Lock ein Aufwärmaufruf und 20 gemessene
Django-Aufrufe ohne Netzwerkstrecke. Die Datenbankpuffer wurden zwischen den Profilen
beibehalten. Die SQL-Spalten sind Einzelmessungen mit
`EXPLAIN (ANALYZE, BUFFERS)` für Zählung und erste Seite (25 Einträge). Die sieben Personenprofile wurden nach der letzten
Vereinfachung ihrer Unterabfrage einzeln im selben Bestand wiederholt.

| Profil | p95 vorher (ms) | p95 danach (ms) | Zählung danach (ms) | Erste Seite danach (ms) |
|---|---:|---:|---:|---:|
| `contacts_boolean` | 301,1 | 296,2 | 64,4 | 71,4 |
| `contacts_select` | 334,9 | 326,2 | 70,5 | 72,3 |
| `contacts_multiselect` | 399,1 | 316,8 | 57,7 | 61,8 |
| `contacts_number` | 314,9 | 258,3 | 44,3 | 47,3 |
| `contacts_date` | 363,5 | 391,0 | 71,6 | 74,4 |
| `contacts_exclude_option` | 368,2 | 373,2 | 89,8 | 87,7 |
| `contacts_exclude_type` | 205,1 | 272,7 | 25,6 | 28,6 |
| `contacts_empty` | 295,2 | 413,8 | 56,7 | 59,1 |
| `contacts_period` | 255,6 | 256,0 | 43,5 | 49,2 |
| `contacts_active_bans` | 167,5 | 185,6 | 0,9 | 0,8 |
| `persons_equality` | 148,7 | 65,7 | 3,0 | 4,2 |
| `persons_range` | 147,3 | 67,8 | 2,9 | 3,8 |
| `persons_contact` | 399,6 | 189,6 | 53,1 | 53,9 |
| `persons_contact_period` | 354,1 | 119,9 | 19,1 | 25,4 |
| `persons_active_bans` | 223,7 | 102,4 | 0,2 | 4,0 |
| `persons_without_contact` | 51,3 | 53,3 | 9,9 | 11,2 |
| `cases_equality` | 77,2 | 105,5 | 3,7 | 6,0 |
| `cases_range` | 81,5 | 100,8 | 7,2 | 9,0 |
| `cases_without_contact` | 47,8 | 52,1 | 9,5 | 9,0 |
| `cases_contact` | 152,7 | 157,2 | 42,4 | 44,7 |
| `cases_contact_period` | 139,6 | 168,2 | 27,8 | 30,9 |
| `contacts_order_time` | 304,6 | 360,3 | 82,7 | 102,6 |
| `contacts_order_number` | 303,3 | 388,1 | 82,5 | 113,4 |
| `contacts_order_date` | 361,2 | 426,0 | 74,8 | 136,5 |
| `contacts_order_person_number` | 293,7 | 317,3 | 77,8 | 90,2 |
| `persons_order_number` | 181,9 | 91,5 | 0,4 | 2,3 |
| `cases_order_number` | 110,7 | 110,4 | 6,2 | 11,6 |

- **Kontakte.** Der parallele Scan für den Ja/Nein-Filter verarbeitete 30.000 Treffer.
  Die Datumssortierung bewertete 60.000 Kontakte und benötigte für die erste Seite
  136,5 ms. Bei dieser Verteilung rechtfertigen die Zeiten keinen zusätzlichen
  JSON-Index. Ein GIN-Index für Enthaltensein liefert weder eine sortierte Datumsfolge
  noch einen geordneten Zahlenbereich.
- **Personen.** Die Gleichheitsabfrage fand über den vorhandenen Dokumentationstyp-Index
  250 Personen. Beim passenden Kontakt nutzte der Plan den Fremdschlüsselindex
  auf der Person des Kontakts. Die Liste ermittelt den letzten sichtbaren Kontakt
  über dieselbe Unterabfrage wie die anpassbaren Spalten. Die erste Seite des
  Kontaktfilters benötigte damit 53,9 statt 202,9 ms und 48.651 statt 85.345
  Zugriffe auf bereits gepufferte Blöcke. Ein zusätzlicher JSON-Index auf Personen
  würde die Ermittlung des letzten Kontakts nicht beschleunigen.
- **Fälle.** Der Scan zählte 250 Fälle mit passendem Ja/Nein-Feld in 3,7 ms.
  Auch der Bereichsfilter und der passende Kontakt blieben deutlich unter Budget.
  Für die gemessenen Fallzahlen ergibt sich kein Bedarf für einen JSON-Index.

Die separate Python-Auswertung der Hausverbote dauerte im Gesamtlauf 42,8 ms, im Personennachlauf 28,0 ms. Die vollständigen
Listenaufrufe mit dem Schalter lagen bei 185,6 ms für Kontakte und 102,4 ms für
Personen (jeweils p95). Die späteren Suchprofile aus
#2865 sind zurückgestellt.

Die gespeicherte Kontaktansicht nutzte in beiden Varianten denselben Ja/Nein-Filter,
dieselbe Zahlenfeldsortierung sowie dieselben Standardspalten plus Zahlenfeld. Der
direkte Aufruf verwendete dafür die persönliche Spalteneinstellung. Nach zwei
Aufwärmrunden wechselte die Reihenfolge von direktem und gespeichertem Aufruf in
30 gemessenen Runden. Der vollständige Ladeweg umfasst auch die Weiterleitung.

| Ladeweg | p95 vorher (ms) | p95 danach, Lauf 1 (ms) | p95 danach, Lauf 2 (ms) |
|---|---:|---:|---:|
| Direkter Listenaufruf | 415,9 | 344,6 | 379,3 |
| Gespeicherte Kontaktansicht | 615,5 | 461,5 | 483,5 |

Der Listenaufruf nutzt seine bereits ermittelte Spaltenkonfiguration auch für den
Vergleich mit der gespeicherten Ansicht. Die Validierung prüft die Sortierung im
bereits geladenen Spaltenkatalog. Dieser übersetzt die Gruppenbezeichnung einmal
je Quelle. Der zweite Lauf lag mit 16,5 ms Reserve unter dem Ziel.

Der gezielte HTTP-Vergleich des Kontaktfilters in der Personenliste verwendete die
Locust-Aufgabe `/clients/ contact entries`, zwei Gunicorn-Worker mit je zwei Threads
und fünf angemeldete Sitzungen mit je einer Sekunde Pause. In jeweils 35 Sekunden
sank der p95 von 600 ms (102 Anfragen) auf 290 ms (127 Anfragen). Beide Durchläufe
blieben ohne Fehler.
