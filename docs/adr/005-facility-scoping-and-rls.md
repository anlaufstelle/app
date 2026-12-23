# ADR-005: Facility-Scoping via Middleware + Row Level Security

- **Status:** Accepted
- **Date:** 2026-04-17
- **Deciders:** Tobias Nix

## Context

Anlaufstelle ist mandantenfähig: eine Installation hostet mehrere Einrichtungen (`Facility`). Daten einer Einrichtung dürfen unter keinen Umständen in einer anderen sichtbar werden — auch nicht bei Programmierfehlern (vergessenes `.filter(facility=…)`), bei manuell konstruierten Querysets im Admin oder bei künftigen Refactorings.

Eine reine Anwendungsschicht-Lösung („alle Querysets gehen über `FacilityScopedManager`") ist korrekt, aber einzeln-fehleranfällig. Ein einziges `Model.objects.all()` an der falschen Stelle bricht die Mandantengrenze.

## Decision

Zwei Schichten, beide aktiv:

1. **Anwendungsschicht:** Jedes facility-gescopte Model erbt einen `FacilityScopedManager`. Das Facility wird in [`src/core/middleware/facility_scope.py`](../../src/core/middleware/facility_scope.py) je Request gesetzt und muss von Views/Services explizit angewendet werden — siehe [Update 2026-07-14](#update-2026-07-14-manager-scoped-nicht-automatisch-arc-01-refs-1346) unten für den realen Mechanismus (`get_scoped_object` bzw. `.for_facility()`).
2. **Datenbankschicht:** PostgreSQL Row Level Security (RLS) ist auf allen mandantenbezogenen Tabellen aktiv ([`0047_postgres_rls_setup.py`](../../src/core/migrations/0047_postgres_rls_setup.py)). Die Middleware setzt eine Session-Variable, gegen die die RLS-Policy filtert. Der Datenbank-Rolle der Anwendung wird `NOSUPERUSER` zugewiesen, damit RLS nicht umgehbar ist.

Ergänzungen für neue facility-gescopte Models sind verbindlich:

- Migration ergänzt das Model in `DIRECT_TABLES` oder `JOIN_TABLES`.
- `EXPECTED_TABLES` in [`src/tests/test_rls.py`](../../src/tests/test_rls.py) wird erweitert.
- Manager + `facility`-FK sind Pflicht.

## Consequences

- **+** Defense-in-Depth: ein vergessenes Filter in der Anwendungsschicht führt nicht zum Datenleck — die Datenbank verweigert die Zeile.
- **+** Funktionaler RLS-Cross-Tenant-Test ([`test_rls_functional.py`](../../src/tests/test_rls_functional.py)) prüft die Garantie regressions-stabil.
- **+** Auch Admin-Queries und Management-Commands sind durch RLS geschützt, sofern sie als Anwendungsrolle laufen.
- **−** Migrations werden komplexer: jede neue Tabelle braucht zwei Stellen (Manager + RLS-Liste).
- **−** Wartungs-Tasks (Migrations selbst, RLS-Setup) müssen mit Superuser-Rolle laufen — der Wechsel ist explizit dokumentiert.

## Alternatives considered

- **Nur Manager-Filter:** Verworfen — siehe Context, einzelner Bug bricht die Garantie.
- **Eine DB pro Facility:** Verworfen — Operativer Aufwand (Migrations × N), Cross-Facility-Auswertungen unmöglich, Backup-Komplexität.
- **Schema-per-Tenant (`django-tenants`):** Verworfen — RLS gibt vergleichbare Isolation mit niedrigerer Komplexität, gemeinsame Auswertungen bleiben einfach.

## References

- [`docs/ops-runbook.md`](../ops-runbook.md) § 9 (RLS-Pflege)
- [CONTRIBUTING.md § Facility-Scoping & Row Level Security](../../CONTRIBUTING.md)
- Commits: `f8ef338` (RLS-Einführung), `b2dbc6a` (session-weite Variable), `4f4273a` (Cross-Tenant-Test)

## Update 2026-05-09: 2-User-Modell für Operator-Tasks (Refs #863)

Postgres macht den per `POSTGRES_USER` angelegten Login-User automatisch zum Bootstrap-Superuser. Der kann sich nicht selbst entrechten. Damit RLS als ehrliche Defense-in-Depth wirkt:

- Bootstrap-User bleibt `postgres` (Superuser, nur Init/Notfall — nicht für Runtime/Wartung).
- **App-User** `anlaufstelle` (`NOSUPERUSER NOBYPASSRLS`) — Django-Runtime; RLS-Policies greifen.
- **Admin-User** `anlaufstelle_admin` (`NOSUPERUSER BYPASSRLS`) — Operator-Tasks (`seed`, `migrate`, `retention-pruning`). Wird vom postgres-Init-Script angelegt.

Operator-Tasks laufen via `compose run` mit `POSTGRES_USER`/`POSTGRES_PASSWORD`-ENV-Override (siehe `dev-ops/deploy/deploy-dev.sh` (dev-only) und [`Makefile`](../../Makefile) `dev-seed`-Target). App-Code nutzt ausschließlich den Runtime-User; kein BYPASSRLS-Toggling am Runtime-User.

## Update 2026-05-10: Anwendungsrollen-Schicht für Superadmin (Refs #867)

Mit Einführung des 5-Rollen-Modells ([ADR-018](018-rollenmodell-superadmin.md)) braucht der `super_admin` einen facility-übergreifenden Lese-Pfad — und zwar bewusst **ohne** dafür einen weiteren DB-User mit `BYPASSRLS` einzuführen, weil der Runtime-User die einzige Verbindung in den Connection-Pool von gunicorn ist.

**Lösung:** Eine **zweite Schicht oberhalb der DB-Rollen** (`anlaufstelle` / `anlaufstelle_admin`):

- Migration [`src/core/migrations/0085_rls_superadmin_bypass.py`](../../src/core/migrations/0085_rls_superadmin_bypass.py) erweitert jede `facility_isolation`-Policy um einen OR-Branch:

  ```sql
  USING (
      facility_id::text = current_setting('app.current_facility_id', true)
      OR current_setting('app.is_super_admin', true) = 'true'
  )
  ```

  Der Vergleich der Einrichtung lautet seit Migration `0264` anders, der OR-Branch ist unverändert: [Nachtrag (2026-12-21)](#nachtrag-2026-12-21-einrichtungsvergleich-als-uuid-refs-3340).

- Die [`FacilityScopeMiddleware`](../../src/core/middleware/facility_scope.py) setzt **pro Request** entweder `app.current_facility_id` (für facility-gebundene User) oder `app.is_super_admin='true'` (für `super_admin`). Beides ist eine Postgres-Session-Variable, gesetzt via `SELECT set_config('app.is_super_admin', 'true', false)` (transaction-scoped via `false`-Flag, oder session-scoped — siehe Middleware).

- **Always-Reset-Pattern (Pool-Leak-Schutz):** Vor jedem Request wird `app.is_super_admin` explizit auf `'false'` zurückgesetzt — auch wenn der vorige Request auf der gleichen DB-Connection ein `super_admin`-Request war. Damit kann ein lecker Pool-Connection nicht ausversehen einem nachfolgenden facility-User Cross-Tenant-Sicht geben. Der Test [`src/tests/test_rls.py`](../../src/tests/test_rls.py) verifiziert das Reset-Verhalten.

**Architektur-Schichtung:**

| Schicht | Mechanismus | Wer steuert? |
|---|---|---|
| 1 (Anwendung) | `FacilityScopedManager.for_facility()` + Mixin-Gating | Django-Code |
| 2 (DB-User) | Runtime-User `anlaufstelle` ist `NOSUPERUSER NOBYPASSRLS` | Init-Script |
| 3 (Anwendungsrolle) | `app.is_super_admin`-Session-Var als OR-Branch in Policies | Middleware (per Request neu gesetzt) |

Schicht 3 ist die neue Ebene, Schichten 1+2 bleiben unverändert. Der Bootstrap-Superuser `postgres` und der Operator-User `anlaufstelle_admin` (BYPASSRLS) bleiben für Init/Wartung; sie sind kein Pfad für `super_admin`-Application-Logic.

**Abgrenzung gegenüber „eigener DB-User":** Der erwogene Alternativ-Weg „dritter DB-User mit `BYPASSRLS` für `super_admin`-Requests" wurde verworfen, weil (a) Django-Connection-Pools pro Worker einen festen User haben, (b) ein dynamischer User-Wechsel per Request einen kompletten neuen Connection-Pool für `super_admin`-Sessions bräuchte, (c) das DSGVO-Audit aufwändiger wird (mehr DB-User = mehr `pg_user`-Rotation), und (d) die Anwendungsrollen-Schicht den gleichen Schutz mit weniger Komplexität bringt.

## Update 2026-07-14: Manager scoped NICHT automatisch (ARC-01, Refs #1346)

Der Scoping-Review zu #1346 hat eine Doku-Drift zwischen dieser ADR und dem realen Code aufgedeckt: Entgegen der ursprünglichen Formulierung oben filtert `FacilityScopedManager` (siehe [`src/core/models/managers.py`](../../src/core/models/managers.py)) **nicht per Default** nach `request.current_facility`. `Model.objects.all()`/`.get(...)` liefern ungefiltert über alle Facilities — erst die expliziten Methoden `.for_facility(facility)`/`.active()`/`.deleted()` scopen. Ein Default-Scoping direkt im Manager wurde bewusst **nicht** nachgerüstet: Cron-Jobs, Management-Commands, Seed-Skripte und der `super_admin`-Anwendungsrolle-Pfad (Update 2026-05-10 oben) laufen alle ohne `request.current_facility` und würden durch einen automatisch scopenden Manager kaputtgehen oder ein stillschweigendes `facility=None`-Leerergebnis liefern.

**Konsequenz für Einzelobjekt-Lookups (Views):** Schicht 1 (Anwendung) ist damit **kein** struktureller Schutz gegen ein vergessenes `facility=`-Filter, sondern erfordert Disziplin an jeder Call-Site — der genaue Fehlermodus, den diese ADR in der Motivation (Context) beschreibt. `get_object_or_404(Model, pk=pk, facility=request.current_facility)` war deshalb ~40× copy-paste über die View-Schicht verteilt. Der neue Helfer [`core.services.scoping.get_scoped_object`](../../src/core/services/scoping.py) ersetzt dieses Muster: er verlangt `request` als Pflichtargument, wendet `facility=request.current_facility` intern IMMER an und wirft `ValueError` statt still ungescoped zu laden, falls `request.current_facility` fehlt. Ein Architektur-Guard (`TestScopedObjectGuard` in [`src/tests/test_architecture_guards_models.py`](../../src/tests/test_architecture_guards_models.py)) verhindert das Wiederauftauchen des alten Musters ohne `facility=`-Kwarg.

Event-Einzel-Lookups bleiben bewusst außen vor: `get_visible_event_or_404` ([`src/core/services/compliance/sensitivity.py`](../../src/core/services/compliance/sensitivity.py)) trägt zusätzlich eine Sensitivitäts-Policy, die `get_scoped_object` nicht kennt.

**Fazit:** Schicht 2 (RLS) bleibt die einzige Ebene, die einen vergessenen Facility-Filter tatsächlich hart abfängt — Schicht 1 ist jetzt strukturell *leichter richtig zu benutzen* (ein Helfer statt copy-paste), aber weiterhin keine Garantie auf DB-Ebene. Die zwei-Schichten-Architektur (Decision oben) bleibt dadurch unverändert korrekt begründet.

## Update 2026-08-01: Tenant-Scope-Guard statt auto-scopendem Manager (Refs #1658)

Das Update oben beschreibt die Lücke; #1658 schließt sie für den Bereich, in dem sie am schärfsten ist: `core_user`, `core_facility` und `core_organization` liegen **außerhalb** von RLS (Auth-Grenze — `super_admin` hat keine Facility, Authentifizierung geht dem Facility-Scoping voraus; siehe `NOT_RLS_SCOPED` in [`src/tests/test_rls.py`](../../src/tests/test_rls.py)). Für alle anderen facility-tragenden Tabellen fängt Schicht 2 einen vergessenen Filter noch ab — für diese drei **nicht**. Auf SQLite (dev/test) fehlt der RLS-Backstop ohnehin vollständig.

**Entscheidung: Guard, nicht Manager.** Das Issue ließ beide Wege zu (auto-scopender Default-Manager mit Opt-out **oder** Lint-/Test-Guard). Gewählt ist der Guard — aus denselben Gründen, die schon im Update 2026-07-14 gegen ein Default-Scoping sprechen, hier aber noch schwerer wiegen:

- **`User` ist das Auth-Model.** Ein auto-scopender Default-Manager läuft in jedem Pfad, der *vor* der Session existiert: Login-Backend, Passwort-Reset, Lockout-Recovery, MFA-Middleware. Genau dort gibt es kein `request.current_facility` — ein Default-Filter liefert dann still ein leeres Ergebnis statt eines Fehlers, und ein Auth-Flow, der still nichts findet, ist schlimmer als einer, der laut scheitert.
- **`Facility`/`Organization` nach Facility zu scopen ist zirkulär.** Der Scope-Träger kann nicht sein eigener Scope-Filter sein.
- **Kontextloser Code ist die Mehrheit.** `django.contrib.auth`, das Django-Admin, Management-Commands, Seed und Cron greifen alle über den Default-Manager auf `User` zu, ohne je einen Request zu sehen. Ein Opt-out müsste an all diesen Stellen nachgezogen werden — eine tiefgreifende Verhaltensänderung mit hohem Regressionsrisiko, kurz vor `release-0.23`, für eine Härtung ohne aktuell ausnutzbaren Befund.
- **Der Guard trifft den realen Fehlermodus.** Das Risiko ist *neuer* View-/Service-Code mit vergessenem Filter. Ein Guard, der genau darauf im Build failt, adressiert das direkt und macht die bewussten Ausnahmen sichtbar, statt sie hinter einem Opt-out-Flag zu verstecken.

**Mechanik:** `TestTenantModelScopeGuard` in [`src/tests/test_architecture_guards_models.py`](../../src/tests/test_architecture_guards_models.py) parst `src/core/views/`, `src/core/forms/` und `src/core/services/` per `ast`, sucht den Knoten `<Model>.objects` für die drei Models und bewertet die **gesamte** Attribut-/Call-Kette darüber. Trägt sie keine Scope-Evidenz (`facility=`, `facility_id=`, `facility__`, `current_facility`, `request.user`), ist es ein Verstoß. AST statt Textsuche, damit mehrzeilige Ketten sicher erfasst werden und Kommentare/Strings nicht mitmatchen. Ein reines `pk=<x>` gilt bewusst **nicht** als Scope — das ist das IDOR-Muster, nicht sein Gegenteil.

`views/system/` bleibt ausgenommen wie bei `TestFacilityScopingGuard` (Update 2026-05-10: Cross-Facility-Sicht ist dort die Aufgabe). Bewusst globale Bestandszugriffe stehen mit Begründung in einer Allowlist je Scan-Bereich, Schlüssel `"<pfad>:<qualname>:<Model>"` — zeilenunabhängig, aber pro Model getrennt, damit ein Freibrief für `Facility` keinen neuen `User`-Zugriff mitdeckt. Ein zweiter Test hält die Allowlist sauber: Einträge ohne zugehörige Call-Site failen als veraltet. Die zwei legitimen Kategorien sind (1) Pre-Auth-Identitätslookups und (2) deploymentweite Compliance-/Super-Admin-Kennzahlen.

Der Guard läuft als `pytest`-Test (Marker `architecture`) und ist damit ohne Makefile-Änderung Teil von `make ci` (`test-parallel`). **Fazit unverändert:** Schicht 1 bleibt Disziplin — der Guard macht das Vergessen jetzt aber laut statt still.

## Nachtrag (2026-10-06): Checkliste, GUC-Semantik, Testdatenbank und Owner-Trennung (Refs #2499)

Vier Stellen dieser ADR beschreiben einen älteren Stand. Der Ist-Stand:

- **Verbindliche Checkliste für neue Models** (Decision): `EXPECTED_TABLES` in [`test_rls.py`](../../src/tests/test_rls.py) wird nicht mehr von Hand erweitert, sondern abgeleitet (#1096). Tabellen mit direktem `facility`-FK erkennt `_direct_scoped_tables()` aus der Model-Registry, abzüglich der Auth-Grenze `NOT_RLS_SCOPED` (heute nur `core_user`; `core_facility` und `core_organization` tragen keinen `facility`-FK und fallen gar nicht erst darunter). Von Hand gepflegt wird nur `JOIN_SCOPED_TABLES` für transitiv gescopte Tabellen; `test_all_models_referencing_direct_scope_are_declared` meldet einen vergessenen Eintrag. Verbindlich bleibt die **RLS-Migration** je neuer Tabelle (`ENABLE`/`FORCE ROW LEVEL SECURITY`, `facility_isolation`-Policy mit Super-Admin-Zweig, Muster im [Nachtrag (2026-12-21)](#nachtrag-2026-12-21-einrichtungsvergleich-als-uuid-refs-3340)). Fehlt sie, schlagen `test_expected_tables_equals_live_db_rls_set` und die Policy-Tests in `test_rls.py` fehl.
- **`set_config(…, false)`** (Update 2026-05-10): Das dritte Argument `is_local=false` macht den Wert **session**-gebunden, nicht transaktionsgebunden. Die Middleware setzt ihn deshalb bei jedem Request neu ([`FacilityScopeMiddleware.__call__`](../../src/core/middleware/facility_scope.py)).
- **Always-Reset-Wert:** Beide Variablen werden bei jedem Request auf `''` zurückgesetzt, nicht auf `'false'`: `app.current_facility_id` auf `''` ohne Einrichtungskontext, `app.is_super_admin` auf `''` für alle außer `super_admin`. Die Policies prüfen `= 'true'`, ein leerer Wert neutralisiert den Bypass also genauso. Dieselbe Korrektur gilt für [ADR-018](018-rollenmodell-superadmin.md#nachtrag-2026-10-06-reset-wert-der-rls-variablen-refs-2499).
- **„Auf SQLite (dev/test) fehlt der RLS-Backstop“** (Update 2026-08-01): falsch. Nach [ADR-004](004-postgresql-only.md) laufen alle Umgebungen auf PostgreSQL (`django.db.backends.postgresql` in `settings/base.py`), auch Tests. Den Backstop prüfen die Tests unter der Rolle `rls_test_role`. Richtig bleibt: Für `core_user`, `core_facility` und `core_organization` gibt es auf **keiner** Umgebung einen RLS-Backstop.
- **Owner-Trennung:** RLS trägt nur, solange die Runtime-Rolle weder Superuser noch BYPASSRLS noch Owner der Tabellen ist. Seit [ADR-033](033-runtime-owner-role-separation.md) ist die Runtime-Rolle kein Owner mehr und kann `FORCE ROW LEVEL SECURITY` und die Append-Only-Trigger nicht per DDL abschalten. Owner ist die BYPASSRLS-Wartungs-Rolle ([ADR-020 Nachtrag](020-three-role-postgres-model.md#nachtrag-2026-10-06-ownership-seit-adr-033-rotation-und-entsperrung-refs-2449)).

## Nachtrag (2026-12-21): Einrichtungsvergleich als uuid (Refs #3340)

Bis Migration `0263` verglichen alle Policies `facility_id::text` mit `app.current_facility_id`. Für diesen Ausdruck führt PostgreSQL keine Statistik. Unter der Anwendungsrolle schätzte der Planer deshalb rund 1 % der Zeilen; bei 2.000 Kontakten las die Seitenabfrage der Kontaktliste den ganzen Bestand. Migration [`0264_rls_facility_uuid_compare.py`](../../src/core/migrations/0264_rls_facility_uuid_compare.py) vergleicht in allen 37 Policies die uuid-Spalte selbst:

```sql
facility_id = (SELECT NULLIF(current_setting('app.current_facility_id', true), '')::uuid)
OR current_setting('app.is_super_admin', true) = 'true'
```

Die Unterabfrage wertet PostgreSQL einmal je Abfrage aus, nicht je geprüfter Zeile. Der Super-Admin-Zweig, der NULL-Zweig im `WITH CHECK` von `core_auditlog`, Befehl und Rollen der Policies sind unverändert.

| Wert von `app.current_facility_id` | Wirkung des Vergleichs |
|---|---|
| nicht gesetzt oder leer | `NULLIF` ergibt NULL, keine Zeile passt |
| ID einer Einrichtung | Zeilen dieser Einrichtung |
| keine UUID | Abbruch mit SQLSTATE `22P02`, sobald eine Zeile geprüft wird; sonst 0 Zeilen |

Ohne gültige Einrichtung gibt der Vergleich keine Zeile frei und lässt keinen Schreibvorgang zu. Einzige Ausnahme bleibt der NULL-Zweig von `core_auditlog`: Einträge ohne Einrichtung, etwa aus der Zeit vor einer Anmeldung, sind bei jedem Wert schreibbar, aber ohne Super-Admin-Zweig nicht lesbar. [`test_rls_facility_uuid_policies.py`](../../src/tests/test_rls_facility_uuid_policies.py) prüft Lesen, Ändern, Löschen und Einfügen in allen 37 Tabellen.

**Warum der Abbruch:** Die Anwendung schreibt nur die ID einer Einrichtung oder den leeren Text in die Variable. Ein anderer Wert ist ein Programmierfehler. Bisher sah er immer aus wie eine leere Einrichtung; jetzt fällt er auf, sobald es Zeilen zu prüfen gibt.

**Schätzung:** Beim Planen kennt PostgreSQL das Ergebnis der Unterabfrage nicht. Der Planer rechnet deshalb für jede Einrichtung mit dem Durchschnitt, also dem Bestand geteilt durch die Zahl der Einrichtungen. Für große Einrichtungen ist das zu niedrig, für kleine zu hoch.

**Grenze:** Der Lesegewinn der Kontaktliste endet je nach Verteilung der Kontakte zwischen 11 und 13 Einrichtungen je Datenbank. Mit jeder Einrichtung sinkt der geschätzte Durchschnitt. Ab einer Zahl in dieser Spanne hielt der Planer es in den Messungen für günstiger, alle Kontakte zu lesen und dann zu sortieren, statt dem Datumsindex der Einrichtung nur bis zur vollen Seite zu folgen. Gelesene Kontakte der Abfrage für die erste Seite, als Fachkraft:

| Einrichtungen in der Datenbank | Text (bis `0263`) | uuid (`0264`) |
|---|---|---|
| 1, 2 und 10, die weiteren mit je 20 Kontakten | 2.000 bis 2.180 | 28 |
| 11, 12 und 13, die weiteren mit je 20 Kontakten | 2.200 bis 2.240 | 2.200 bis 2.240 |
| 25, die weiteren mit je 20 Kontakten | 1.800 | 2.480 |
| 2 und 10 gleich große | 2.000 | 28 |
| 13 gleich große | 2.000 | 2.000 |

Bedingungen: PostgreSQL-Testdatenbank unter der Testrolle, die den Policies unterliegt; 2.000 Kontakte in der eigenen Einrichtung, davon 1.800 für die Fachkraft sichtbar; Statistik unmittelbar vorher mit `ANALYZE` erneuert. Eine zweite Messung mit bis zu 50 Einrichtungen ergab dieselbe Grenze, auch für die Assistenz. Andere Bestände können sie verschieben. Oberhalb liest die Abfrage wieder ungefähr so viel wie vor `0264`; Ergebnis und Einrichtungsgrenze sind davon nicht berührt. [`test_event_list.py`](../../src/tests/test_event_list.py) prüft das Leselimit nur mit einer Einrichtung.

**Gemessen** unter der Anwendungsrolle in einer Datenbank mit einer großen (21.000 Kontakte) und einer kleinen Einrichtung (200 Kontakte), Median der Datenbankzeit in ms, Fachkraft:

| Abfrage | groß: Text | groß: uuid | klein: Text | klein: uuid |
|---|---|---|---|---|
| Alle sichtbaren Kontakte zählen | 6,7 | 1,8 | 7,4 | 3,7 |
| Kontaktliste, erste Seite | 51 | 36 | 22 | 23 |
| Kontaktliste, letzte Seite | 63 | 52 | 22 | 23 |
| Suche, häufiges Wort | 158 | 103 | 19 | 18 |
| Suche, Person | 159 | 83 | 20 | 19 |
| Zeitstrom, heute | 54 | 58 | 40 | 41 |

Der Zeitstrom der großen Einrichtung brauchte in zwei Messungen 7 bis 20 % mehr Datenbankzeit (3 bis 10 ms). Einige seiner kleinen Abfragen lesen jetzt alle Personen statt einzelner.

**Warum die Unterabfrage:** Ohne sie wertet PostgreSQL Variable und Umwandlung je geprüfter Zeile aus. Das Zählen von 21.000 Kontakten dauerte in einer weiteren Messung mit zwei gleich großen Einrichtungen 25,5 ms, mit Unterabfrage 5,2 ms und mit dem früheren Textvergleich 13,6 ms.

**Muster für neue Tabellen** mit eigener `facility_id`:

```sql
ALTER TABLE core_beispiel ENABLE ROW LEVEL SECURITY;
ALTER TABLE core_beispiel FORCE ROW LEVEL SECURITY;
CREATE POLICY facility_isolation ON core_beispiel
    USING (
        facility_id = (SELECT NULLIF(current_setting('app.current_facility_id', true), '')::uuid)
        OR current_setting('app.is_super_admin', true) = 'true'
    );
```

Transitiv gescopte Tabellen setzen denselben Vergleich in die Unterabfrage auf die Elterntabelle, siehe `JOIN_TABLES` in `0264`. Die älteren RLS-Migrationen (etwa `0047` und `0180`) enthalten den Textvergleich und sind keine Vorlage mehr. Eine Kopie davon meldet `test_policies_compare_the_facility_column_as_uuid`, einen Vergleich ohne Unterabfrage `test_policies_read_the_facility_setting_once_per_statement`, beide in `test_rls_facility_uuid_policies.py`.
