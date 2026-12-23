# Manuelle Test-Matrix — Sektion D

> Teil der [Manual-Test-Matrix](manual-test-matrix.md) (Refs #1071 Block B). Setup-Block, Status-Legende, TC-ID-Schema, Browser-/Mobile-Konventionen und die Anhänge stehen im [Hub](manual-test-matrix.md); die Gesamtübersicht in `test-matrix-index.md`.

---

## SEKTION D — Entwickler-Probes (LOKAL/SSH)

> **Zielgruppe:** Tobias / Server-Admin. Diese Tests erfordern direkten Zugriff auf den Server (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, lokale `manage.py`-Befehle). Auf [`dev.anlaufstelle.app`](https://dev.anlaufstelle.app) nur durch Tobias oder per SSH durchführbar. Sie verifizieren Schema-Constraints (`on_delete`-Verhalten, RLS-Force, Encryption-at-Rest, Hash-Ketten) und Betriebsfähigkeit (DB-Rollen, Backup/Restore, Retention-Cron), die in Anwender-Tests nicht prüfbar sind. Aktuelle Fallzahl: siehe `test-matrix-index.md`.

Lokale `python manage.py <command>`-Beispiele beziehen sich auf eine isolierte Entwicklungsdatenbank. Im Produktions-Stack laufen Wartungsbefehle über `docker compose -f docker-compose.prod.yml run --rm maintenance <command>` (Admin-DB-Rolle); zusätzliche Compose-Dateien des Betriebs-Runbooks bei entsprechendem Stack ergänzen. Auf dem Server von `dev.anlaufstelle.app` beginnt jeder dieser Aufrufe stattdessen mit `docker compose -f docker-compose.dev.yml --env-file .env.dev`; die in dieser Sektion genannten Dienste und der Medienpfad heißen dort gleich. Negative Proben unter der App-Rolle werden ausdrücklich als solche beschrieben.

### D.CLIENT

#### DEV-CLIENT-15 — PROTECT: Klient mit aktivem Fall lässt sich nicht direkt löschen

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Personen / Kaskade | admin | — | — | `test_clients_protect.py` |

**Voraussetzung:** Klient:in mit mindestens einem `Case` (Status egal — entscheidend ist die FK-Beziehung).

**Code-Referenz:**
- `src/core/models/case.py` (`Case.client`) — `Case.client on_delete=PROTECT` mit explizitem help_text: „PROTECT verhindert versehentliches Löschen einer Person mit aktiven Fällen."

**Schritte:**
1. `python manage.py shell`.
2. `from django.db.models.deletion import ProtectedError`.
3. `Client.objects.get(id=<uuid>).delete()` direkt aufrufen.
4. Den Fall zuerst löschen (`Case.objects.filter(client_id=<uuid>).delete()`), dann erneut `Client.delete()`.
5. UI-Probe (optional): Versuch über Admin / DeletionRequest-Workflow — Fehlermeldung an User-Oberfläche prüfen.

**Erwartetes Ergebnis:**
- Schritt 3 wirft `ProtectedError` mit Verweis auf den blockierenden Case.
- Schritt 4 funktioniert: nach Case-Löschung lässt sich der Klient löschen.
- Über die UI führt der reguläre Pfad zu einem `DeletionRequest` (Soft-Delete), nicht zum Hard-Delete — der PROTECT-Constraint ist die letzte Verteidigungslinie.

**DSGVO/Security-Note:**
- Schützt vor unbeabsichtigtem Verlust von Fallhistorie (Art. 5 Abs. 1 lit. d Richtigkeit / lit. e Speicherbegrenzung) und vor Audit-Lücken (Art. 30 Verarbeitungsverzeichnis).

**Status:** ☐ Offen

### D.CASE

#### DEV-CASE-13 — CASCADE: Fall löschen entfernt Goals und Milestones

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Fälle / Kaskade | admin | — | — | `test_cases_cascade.py` |

**Voraussetzung:** Fall mit ≥ 3 `OutcomeGoal` und je Goal ≥ 2 `Milestone` (Seed oder manuell anlegen).

**Code-Referenz:**
- `src/core/models/outcome.py` (`OutcomeGoal.case`) — `OutcomeGoal.case on_delete=CASCADE`.
- `src/core/models/outcome.py` (`Milestone.goal`) — `Milestone.goal on_delete=CASCADE`.

**Schritte:**
1. `python manage.py shell` öffnen.
2. Case-UUID notieren, IDs der Goals/Milestones zählen (`Case.objects.get(...).goals.count()`, `goal.milestones.count()`).
3. `Case.objects.get(id=<uuid>).delete()` ausführen.
4. Erneut `OutcomeGoal.objects.filter(case_id=<uuid>).count()` und `Milestone.objects.filter(goal__case_id=<uuid>).count()`.
5. AuditLog prüfen: erfasst Lösch-Kette oder mindestens den Case-Delete?

**Erwartetes Ergebnis:**
- Alle abhängigen Goals + Milestones sind weg (Count = 0).
- Keine `IntegrityError`; Django räumt per `on_delete=CASCADE` im ORM auf. Die PostgreSQL-Fremdschlüssel dieser Tabellen stehen auf `NO ACTION`, ein `DELETE` per `psql` prüft diesen Fall nicht.
- AuditLog: mindestens ein Eintrag für den Case-Delete (Cascade-Nebenwirkungen ggf. nicht protokolliert — Lücke dokumentieren).

**Getrennt zu bewerten:**
- **Modellvertrag (dieser Ablauf):** Die ORM-Kaskade ist durch `src/tests/test_cases_cascade.py` abgedeckt. Diese Tests prüfen keinen Protokolleintrag.
- **Regulärer Löschweg der Anwendung:** Verschieben in den Papierkorb, bei Personen „Mit Zusatzangaben“ erst nach genehmigtem Löschantrag, sonst direkt ([ADR-044](../adr/044-fall-loeschpfad.md) §1). Er schreibt `CASE_SOFT_DELETED`; Nachweis in `src/tests/test_case_deletion_workflow.py`. Dieser Nachweis erfüllt die Auditzeile des direkten Aufrufs oben nicht.

**Offener Punkt:** `Case.delete()` in der Shell schreibt auf v0.99.14 keinen Protokolleintrag, die Auditzeile im erwarteten Ergebnis wird damit nicht erfüllt. ADR-044 regelt den Anwendungsweg und trifft keine Aussage zur Protokollierung des direkten Aufrufs. Ob sie gefordert bleibt, ist nicht entschieden; das Soll ist bis dahin unverändert (#3313).

**DSGVO/Security-Note:**
- Direktes `Case.delete()` umgeht den regulären Löschweg (Papierkorb, Sperrprüfung und gegebenenfalls Vier-Augen-Antrag). Dieser Test prüft die ORM-Kaskade der Modelle, nicht den User-Pfad.

**Status:** ☐ Offen

---

#### DEV-CASE-14 — SET_NULL: Fall löschen löst Events ab, behält sie aber

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Fälle / Kaskade | admin | — | — | `test_cases_cascade.py` |

**Voraussetzung:** Fall mit ≥ 2 zugeordneten `Event`s (`event.case = <fall>`).

**Code-Referenz:**
- `src/core/models/event.py` (`Event.case`) — `Event.case on_delete=SET_NULL, null=True`.

**Schritte:**
1. Shell: Event-UUIDs notieren, `Event.objects.filter(case_id=<uuid>).values_list('id', 'case_id')` ausgeben.
2. `Case.objects.get(id=<uuid>).delete()`.
3. Erneut `Event.objects.filter(id__in=[…]).values_list('id', 'case_id')`.
4. UI-Gegenprobe: Klient-Detail öffnen → Timeline zeigt die Events weiterhin (ohne Fall-Verlinkung).

**Erwartetes Ergebnis:**
- Events existieren weiter, `event.case_id` ist nun `NULL`.
- Keine Daten-Verluste an den Events (Texte, Anhänge bleiben).
- Klient-Timeline zeigt die Events ohne Fall-Badge.

**DSGVO/Security-Note:**
- Wichtig für Art. 5 Abs. 1 lit. e: Dokumentations-Inhalte (Beratungsverlauf) dürfen nicht durch Fall-Bereinigung verloren gehen.

**Status:** ☐ Offen

### D.DEL

#### DEV-DEL-06 — AuditLog: DELETION_REQUESTED + DELETION_APPROVED/REJECTED

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| DeletionRequests | leitung + fachkraft + admin | — | — | `test_deletion_approval_audit.py` |

**Voraussetzung:** ENT-DEL-01 (Antrag auf ein Ereignis) + ENT-DEL-03 (Genehmigung) + ENT-DEL-04 (Ablehnung eines zweiten Antrags) durchgeführt; PKs der beiden `DeletionRequest`s (`dr_ok`, `dr_rej`) notiert.

**Schritte:**
1. Als `admin` (Einrichtungsadmin; `AuditLogListView` verlangt `FacilityAdminRequiredMixin`) `/audit/?action=deletion_requested`, `/audit/?action=deletion_approved` und `/audit/?action=deletion_rejected` aufrufen.
2. Gegenprüfung in der Shell: `AuditLog.objects.filter(target_type="DeletionRequest", target_id__in=[str(dr_ok.pk), str(dr_rej.pk)]).values_list("action", "user__username", "target_id", "detail")`.
3. Lösch-Eintrag des genehmigten Ereignisses: `AuditLog.objects.filter(action="delete", target_type="Event", target_id=str(dr_ok.target_id))`.
4. Idempotenz in der Shell: `create_or_get_event_deletion_request(event, fachkraft, "x")` (`core.services.events.deletion`) zweimal hintereinander auf ein Ereignis ohne offenen Antrag; `deletion_requested`-Einträge für dieses Ereignis zählen.

**Erwartetes Ergebnis:**
- Jede Workflow-Stufe hat **einen eigenen** Eintrag mit `target_type="DeletionRequest"`, `target_id=str(<dr>.pk)`, `detail={"target_event": "<event_pk>"}`:
  - `deletion_requested` (`DELETION_REQUESTED`) je Antrag, `user` = antragstellende Fachkraft — **fehlt er, ist der Testfall rot**;
  - `deletion_approved` (`DELETION_APPROVED`) für `dr_ok`, `user` = genehmigende Leitung — **fehlt er, ist der Testfall rot**;
  - `deletion_rejected` (`DELETION_REJECTED`) für `dr_rej`, `user` = ablehnende Leitung — **fehlt er, ist der Testfall rot**.
- `detail` enthält keine Begründung (`reason` lebt nur in `DeletionRequest.reason`, Refs #1093).
- Schritt 3: zusätzlich genau ein `delete`-Eintrag (`target_type="Event"`, `detail={document_type, client_id, occurred_at}`) aus `soft_delete_event` — nur für den genehmigten Antrag, keiner für `dr_rej`.
- Schritt 4: ein laufender Antrag wird zurückgegeben, kein zweiter `deletion_requested`-Eintrag.

**Code-Beleg:** `create_or_get_event_deletion_request`, `approve_deletion`, `reject_deletion` (`src/core/services/events/deletion.py`), `soft_delete_event` (`src/core/services/events/crud.py`), `AuditLog.Action.DELETION_*` (`src/core/models/audit.py`); Unit-Tests `test_deletion_request_creation_writes_audit`, `test_request_deletion_is_idempotent_no_duplicate_audit`, `test_approve_deletion_writes_audit`, `test_reject_deletion_writes_audit` (`src/tests/test_deletion_approval_audit.py`).

**DSGVO/Security-Note:**
- Art. 5 Abs. 2 (Rechenschaftspflicht, Refs #932): Antrag, Genehmigung und Ablehnung stehen je als eigener, hash-verketteter AuditLog-Eintrag im Audit-Trail; die `DeletionRequest`-Tabelle allein genügt dafür nicht.

**Status:** ☐ Offen

### D.RET

#### DEV-RET-02 — Bulk-Approve: 5 ablaufende Einträge genehmigen

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | leitung | C/F/S | ⚪ | `test_retention_dashboard.py` |

**Voraussetzung:** 5 fällige Ereignisse ohne Hold von Personen „Mit Zusatzangaben“ mit ausstehendem Löschvorschlag, noch ohne Erstfreigabe. `python src/manage.py enforce_retention --propose --facility "<Einrichtungsname>"` legt die Vorschläge an; ohne `--facility` verarbeitet schon dieser Lauf alle Einrichtungen einschließlich fälliger Wiedervorlagen. Zwei verschiedene aktive Konten derselben Einrichtung mit Rolle Leitung oder Anwendungsbetreuung und dem Recht „Löschbestätigung“; keines der beiden hat den Vorschlag selbst gestellt.

**Vorbereitung:**
- `/retention/` als erste Person geöffnet.
- Die 5 Vorschläge markiert.

**Schritte:**
1. „Freigabe erteilen“ klicken und den Dialog bestätigen (erste Freigabe).
2. Als zweite Person `/retention/` öffnen, dieselben 5 Vorschläge markieren und erneut „Freigabe erteilen“ bestätigen.
3. Anschließend `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` ausführen.
4. Ereignisse, Person und Audit-Log prüfen.

**Erwartetes Ergebnis:**
- Nach Schritt 1 bleiben die Vorschläge ausstehend („1 von 2 Freigaben“). Dieselbe Person kann die zweite Freigabe nicht erteilen.
- Nach Schritt 2 zählen sie unter „Freigegeben“.
- Nach Schritt 3 sind die Ereignisse soft-gelöscht und ihre Inhalte redigiert. Über diesen Ereignispfad wird die Person erst anonymisiert, wenn kein aktives Ereignis von ihr verbleibt, mindestens eines ihrer gelöschten Ereignisse `deleted_by=None` trägt (Löschung durch den Aufbewahrungslauf) und kein Schutz wie Hold oder Verarbeitungseinschränkung entgegensteht. Daneben von Hand gelöschte Ereignisse verhindern die Anonymisierung nicht.
- Audit je Ereignis: `retention_proposal_first_approved` mit der ersten und `retention_proposal_approved` mit der zweiten Person.

**Code-Referenz:** `src/core/retention/proposals.py` (`approve_proposal`), `src/tests/test_retention_two_person_approval.py`.

**DSGVO/Security-Note:**
- Die manuelle Freigabe folgt dem Zwei-Personen-Verfahren aus [ADR-021](../adr/021-retention-modell.md). Die optionale Auto-Freigabe ist nicht Teil dieses Falls.

**Status:** ☐ Offen

---

#### DEV-RET-04 — Bulk-Reject: 2 Vorschläge ablehnen → keine Löschung

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | leitung | C/F/S | ⚪ | `test_retention_dashboard.py` |

**Voraussetzung:** 2 fällige Ereignisse „Mit Zusatzangaben“ mit ausstehendem Löschvorschlag, ohne Hold.

**Vorbereitung:**
- `/retention/` geöffnet. IDs der beiden Ereignisse notiert.

**Schritte:**
1. Die 2 Vorschläge markieren.
2. „Ablehnen“ klicken und den Dialog „Ausgewählte Vorschläge ablehnen (keine Löschung)?“ bestätigen.
3. `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` ausführen.
4. Beide Ereignisse in der DB und das Audit-Log prüfen.

**Erwartetes Ergebnis:**
- Beide Vorschläge haben den Status abgelehnt; eine bereits erteilte erste Freigabe ist verworfen.
- Nach Schritt 3 existieren beide Ereignisse aktiv und mit unveränderten Inhalten. Eine Ablehnung ist keine Löschfreigabe.
- Audit je Ereignis: Kategorie `retention_proposal_rejected` mit der ablehnenden Person.
- Ein neuer Vorschlag kann frühestens nach Ablauf von `retention_rejected_retry_days` (Vorgabe 365 Tage) entstehen und braucht wieder zwei Freigaben.

**Code-Referenz:** `src/core/retention/proposals.py` (`reject_proposal`, `create_proposals_for_facility`), `src/tests/test_retention_deadlines.py`.

**DSGVO/Security-Note:**
- Die Ablehnung einer fristbedingten Löschung entscheidet nicht über einen Löschantrag der betroffenen Person nach Art. 17.

**Status:** ☐ Offen

---

#### DEV-RET-05 — Hold auf einzelnen Eintrag setzen → Auto-Löschung blockiert

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | leitung | C | ⚪ | `test_retention_dashboard.py` |

**Voraussetzung:** ein fälliges Ereignis „Mit Zusatzangaben“ mit ausstehendem Löschvorschlag. In den Einstellungen der Einrichtung sind neue Holds für Ereignisse freigeschaltet (`legal_hold_event_enabled=True`, Voreinstellung); sonst fehlt „Hold setzen“ und die Anlage wird abgelehnt. Für die Gegenprobe (Schritte 6 bis 8) zusätzlich zwei fällige Ereignisse A und B bei „Nur Pseudonym“, die ohne Freigabe automatisch löschbar sind: gleicher Dokumentationstyp, `occurred_at` älter als `retention_identified_days`, kein Hold und kein sonstiger Schutz. A und B erst nach Schritt 5 anlegen, sonst löscht sie bereits der Lauf in Schritt 4.

**Vorbereitung:**
- `/retention/` geöffnet. IDs notieren.

**Schritte:**
1. An der Vorschlagskarte „Hold setzen“ wählen.
2. Begründung („Laufendes Verfahren“) eingeben. Für eine unbefristete Sperre „Ablaufdatum“ leer lassen.
3. „Hold erstellen“ klicken.
4. `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` ausführen.
5. Vorschlagskarte, Ereignis und Audit-Log prüfen.
6. Gegenprobe zur Sperrwirkung: A und B anlegen und `python src/manage.py enforce_retention --propose --facility "<Einrichtungsname>"` ausführen.
7. Nur an der Vorschlagskarte von A einen Hold mit der Begründung „Gegenprobe“ setzen. B bleibt ohne Hold.
8. Den Lauf aus Schritt 4 wiederholen und A und B prüfen.

**Erwartetes Ergebnis:**
- Die Karte zeigt den Vorschlag als gehalten, mit Begründung, anlegender Person und „Hold aufheben“.
- POST an `/partials/retention/<uuid>/hold/` erfolgreich (HTTP 200).
- Cron-Lauf überspringt Eintrag (kein Anonymize/Delete). Bei „Mit Zusatzangaben“ verhindert schon die fehlende Freigabe die Löschung; dieser Fortbestand allein belegt die Sperrwirkung nicht.
- Nach Schritt 8 ist B soft-gelöscht und A aktiv mit unveränderten Inhalten. Dieser Unterschied belegt die Sperrwirkung.
- Audit-Log: Kategorie `legal_hold_created` mit der setzenden Person.
- DEV-RET-06 läuft mit dem Ereignis „Mit Zusatzangaben“ aus Schritt 1 weiter.

**DSGVO/Security-Note:**
- Hold = berechtigtes Interesse (z.B. laufende Ermittlung) sticht Löschpflicht (Art. 17 Abs. 3 lit. b/e).

**Status:** ☐ Offen

---

#### DEV-RET-06 — Hold dismissen → Frist läuft normal weiter

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | leitung | C | ⚪ | `test_retention_dashboard.py` |

**Voraussetzung:** DEV-RET-05 abgeschlossen — gehaltener Vorschlag mit aktivem Hold.

**Vorbereitung:**
- `/retention/` geöffnet.

**Schritte:**
1. An der gehaltenen Vorschlagskarte „Hold aufheben“ klicken und die Rückfrage „Hold aufheben?“ bestätigen. Für Ereignis-Holds gibt es kein Feld für einen Aufhebungsgrund.
2. `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` ausführen.
3. Vorschlagskarte, Ereignis und Audit-Log prüfen.

**Erwartetes Ergebnis:**
- Der Vorschlag ist wieder ausstehend, ohne Freigabe. Auch bei überschrittener Frist bleibt das Ereignis aktiv, bis zwei Personen neu freigegeben haben (DEV-RET-02).
- Audit: Kategorie `legal_hold_dismissed` mit der aufhebenden Person. `detail.reason` enthält bei Ereignis-Holds den **ursprünglichen Sperrgrund** („Laufendes Verfahren“); er ist kein Grund für die Aufhebung.

**Offener Punkt:** Der frühere Prüfplan verlangte die Eingabe einer Aufhebungsbegründung („Verfahren abgeschlossen“). Die Oberfläche bietet sie für Ereignis-Holds nicht an. Ob sie gefordert ist, ist fachlich nicht entschieden (#3313). Dieser Ablauf belegt keinen protokollierten Aufhebungsgrund.

**DSGVO/Security-Note:**
- Nach Wegfall des Hold-Grundes greift Löschpflicht wieder (Art. 17 Abs. 1).

**Status:** ☐ Offen

---

#### DEV-RET-07 — Anonyme Ereignisse nach 90 Tagen

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | admin | C | ⚪ | `test_retention_dashboard.py` |

**Voraussetzung:** Einrichtungs-Einstellung `retention_anonymous_days=90`; zwei isolierte Testereignisse mit `is_anonymous=True`, `is_deleted=False`, ohne Person und ohne Legal Hold. Dokumentationstyp ohne eigene `retention_days`.

**Vorbereitung:** In der lokalen Testdatenbank gezielt `Event.occurred_at` eines Ereignisses auf vor 91 Tagen setzen, das Kontrollereignis auf vor 89 Tagen. IDs notieren. Keine pauschale Änderung aller Datensätze.

**Code-Referenz:** `src/core/retention/strategies.py` (`iter_strategies`, Kategorie `anonymous`).

**Laufumfang:** `--facility` verarbeitet die gesamte Einrichtung, nicht nur die vorbereiteten Ereignisse. Andere fällige Ereignisse, etwa aus Seed-Daten, zählen ebenfalls mit. Vor und nach jedem Lauf die Gesamtzahl und den Zustand der notierten Test-IDs vergleichen; den Trockenlauf nicht als reine Testdaten-Zählung werten.

**Schritte:**
1. Aus dem Repository mit aktivierter virtueller Umgebung `python src/manage.py enforce_retention --dry-run --facility "<Einrichtungsname>"` ausführen; erwartete Anzahl mit den vorbereiteten Ereignissen abgleichen.
2. `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` ausführen (DB-Rolle mit RLS-Bypass erforderlich).
3. Beide Ereignisse in der DB vergleichen.

**Erwartetes Ergebnis:**
- Das 91 Tage alte Ereignis ist soft-gelöscht (`is_deleted=True`), seine Inhaltsdaten sind redigiert.
- Das 89 Tage alte Kontrollereignis bleibt aktiv und unverändert.
- Kein Personen-Datensatz wird für ein Ereignis ohne Person anonymisiert.

**Status:** ☐ Offen

---

#### DEV-RET-08 — „Nur Pseudonym“: Ereignisse nach 365 Tagen

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | admin | C | ⚪ | `test_retention_dashboard.py` |

**Voraussetzung:** `retention_identified_days=365`; Person mit `contact_stage=Client.ContactStage.IDENTIFIED` (UI: „Nur Pseudonym“), genau zwei aktive Ereignisse ohne Hold. Dokumentationstyp ohne eigene `retention_days`; `retention_use_k_anonymization=False`.

**Vorbereitung:** Gezielt `Event.occurred_at` auf vor 366 bzw. vor 364 Tagen setzen. `Client.created_at` beeinflusst diese Frist nicht.

**Code-Referenz:** `src/core/retention/strategies.py` (`iter_strategies`), `src/core/retention/anonymization.py` (`anonymize_clients`).

**Laufumfang:** `--facility` verarbeitet die gesamte Einrichtung, nicht nur die vorbereiteten Ereignisse. Andere fällige Ereignisse, etwa aus Seed-Daten, zählen ebenfalls mit. Vor und nach jedem Lauf die Gesamtzahl und den Zustand der notierten Test-IDs vergleichen; den Trockenlauf nicht als reine Testdaten-Zählung werten.

**Schritte:**
1. `python src/manage.py enforce_retention --dry-run --facility "<Einrichtungsname>"` ausführen.
2. `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` ausführen; Ereignisse und Person prüfen.
3. Auch das Kontrollereignis gezielt auf vor 366 Tagen setzen und den Live-Aufruf wiederholen.

**Erwartetes Ergebnis:**
- Nach Schritt 2 ist nur das ältere Ereignis soft-gelöscht; die Person bleibt wegen des aktiven Kontrollereignisses unverändert.
- Nach Schritt 3 sind beide Ereignisse soft-gelöscht; erst jetzt wird die Person anonymisiert (Pseudonym `Gelöscht-…`, Notizen redigiert).
- Die Ereigniszeilen bleiben vorhanden; die Audit-Spur enthält `DELETE` mit Kategorie `client_anonymized`.

**Status:** ☐ Offen

---

#### DEV-RET-09 — „Mit Zusatzangaben“: Frist ab Fallabschluss

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | admin | C | ⚪ | `test_retention_dashboard.py` |

**Voraussetzung:** `retention_qualified_days=3650`; Person mit `contact_stage=Client.ContactStage.QUALIFIED` (UI: „Mit Zusatzangaben“). Drei aktive Ereignisse mit `occurred_at` vor 4000 Tagen: eines in einem geschlossenen Fall, eines in einem offenen Fall und eines ohne Fall. Kein Hold, Dokumentationstyp ohne eigene `retention_days`.

**Vorbereitung:** Geschlossenen Fall mit `status=Case.Status.CLOSED` und `Case.closed_at` vor 3649 Tagen vorbereiten. Der offene Fall hat eine junge fachliche Aktivität (`Case.last_activity_at` innerhalb der Frist). Nach dem Anlegen der Ereignisse kontrollieren, dass die Werte so stehen.

**Code-Referenz:** `src/core/retention/strategies.py` (`iter_strategies`, Kategorie `qualified`). Fristbeginn: geschlossener Fall ab `closed_at`, offener Fall ab letzter fachlicher Fallaktivität (Fallback Anlage), ohne Fall ab `occurred_at`.

**Laufumfang:** `--facility` verarbeitet die gesamte Einrichtung, nicht nur die vorbereiteten Ereignisse. Andere fällige Ereignisse, etwa aus Seed-Daten, zählen ebenfalls mit. Vor und nach jedem Lauf die Gesamtzahl und den Zustand der notierten Test-IDs vergleichen; den Trockenlauf nicht als reine Testdaten-Zählung werten.

**Schritte:**
1. `python src/manage.py enforce_retention --dry-run --facility "<Einrichtungsname>"` ausführen: von den drei Ereignissen ist nur das ohne Fall fällig.
2. Nur `Case.closed_at` des geschlossenen Falls auf vor 3651 Tagen setzen und den Trockenlauf wiederholen: jetzt ist zusätzlich das Ereignis im geschlossenen Fall fällig.
3. `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` ohne vorherige Freigabe ausführen; alle drei Ereignisse prüfen.
4. `python src/manage.py enforce_retention --propose --facility "<Einrichtungsname>"` ausführen, **nur** den Vorschlag zum Ereignis im geschlossenen Fall durch zwei berechtigte Personen freigeben (DEV-RET-02) und den Live-Lauf wiederholen.
5. Alle drei Ereignisse und die Person prüfen.

**Erwartetes Ergebnis:**
- Nach Schritt 3 sind alle drei Ereignisse aktiv: Fälligkeit allein genügt bei „Mit Zusatzangaben“ nicht.
- Nach Schritt 4 ist nur das freigegebene Ereignis im abgelaufenen geschlossenen Fall soft-gelöscht.
- Das Ereignis im offenen Fall bleibt trotz altem `occurred_at` aktiv und nicht fällig. Das Ereignis ohne Fall ist fällig und bleibt ohne Freigabe aktiv.
- Die Person bleibt wegen der aktiven Ereignisse unverändert.
- Die Frist ist eine Einrichtungs-Einstellung; dieser Test belegt keine allgemeine gesetzliche Zehnjahrespflicht.

**Status:** ☐ Offen

---

#### DEV-RET-10 — `enforce_retention --dry-run` zeigt Aktionen ohne Schreiben

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | admin (CLI) | — | ⚪ | `test_retention_dashboard.py` |

**Voraussetzung:** DEV-RET-07/08/09 (mehrere ablaufende Datensätze in DB)

**Vorbereitung:**
- Shell-Zugang mit Django-Env.
- DB-Snapshot vor Lauf (`pg_dump`).

**Schritte:**
1. `python src/manage.py enforce_retention --dry-run` ausführen.
2. Output lesen: Zeilen der Form `[dry-run] Would soft-delete N event(s) in total.` und `[dry-run] Would anonymize N client(s) in total.`, daneben Summen für weitere Bestände.
3. DB-Snapshot mit aktueller DB vergleichen.

**Erwartetes Ergebnis:**
- Stdout listet pro Datensatz: ID, Typ, geplante Aktion (Anonymize/Delete), Begründung.
- DB unverändert (kein Schreibvorgang).
- Exit-Code 0.

**Offener Punkt:** Auf v0.99.14 meldet das Kommando Summen. Eine Liste mit ID, Typ und Begründung je Datensatz gibt es nicht, der erste Punkt des erwarteten Ergebnisses wird damit nicht erfüllt. Ob die Einzelliste gefordert bleibt, ist nicht entschieden; das Soll ist bis dahin unverändert (#3313). Die Summen prüfen auch nicht die Freigabebelege bei „Mit Zusatzangaben“.

**DSGVO/Security-Note:**
- Trockenlauf = Vorab-Kontrolle vor unwiderruflicher Anonymisierung/Löschung (Risikofolgenabschätzung Art. 35).

**Status:** ☐ Offen

---

#### DEV-RET-11 — Dokumentationstyp-Frist statt Event-Sensitivity

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | admin | C | — | `test_retention_sensitivity.py` |

**Voraussetzung:** Zwei Ereignis-Dokumentationstypen (`entity_type=EVENT`) mit gleicher `sensitivity`, aber `retention_days=30` bzw. `60`. Je ein anonymes Ereignis ohne Hold, beide mit `occurred_at` vor 31 Tagen; `retention_anonymous_days=90`.

**Code-Referenz:** `src/core/retention/strategies.py` (`iter_strategies`, Kategorie `document_type`), `src/core/models/document_type.py` (`DocumentType.retention_days`).

**Laufumfang:** `--facility` verarbeitet die gesamte Einrichtung, nicht nur die vorbereiteten Ereignisse. Andere fällige Ereignisse, etwa aus Seed-Daten, zählen ebenfalls mit. Vor und nach jedem Lauf die Gesamtzahl und den Zustand der notierten Test-IDs vergleichen; den Trockenlauf nicht als reine Testdaten-Zählung werten.

**Schritte:**
1. `python src/manage.py enforce_retention --dry-run --facility "<Einrichtungsname>"` ausführen.
2. `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` ausführen; beide Ereignisse in der DB prüfen.
3. `occurred_at` des verbleibenden Ereignisses auf vor 61 Tagen setzen und die Aufrufe wiederholen.

**Erwartetes Ergebnis:**
- Nach Schritt 2 ist nur das Ereignis mit 30-Tage-Typ soft-gelöscht; das mit 60-Tage-Typ bleibt aktiv.
- Nach Schritt 3 ist auch das zweite Ereignis soft-gelöscht.
- Maßgeblich ist `DocumentType.retention_days`, kein `Event.sensitivity` oder `retention_event_normal_days`. Andere passende Retention-Strategien können ein Ereignis früher auswählen.
- Der Trockenlauf schreibt keine Lösch- oder Anonymisierungs-Aktion.

**Status:** ☐ Offen

---

#### DEV-RET-12 — `enforce_retention` räumt liegengebliebene Import-Läufe ab (STALE_DAYS=7)

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Aufbewahrung | admin (CLI) | — | — | `test_import_engine.py::TestCleanupStaleImportJobs` |

**Voraussetzung:** Zwei Einrichtungen in einer lokalen Testdatenbank. In der ersten ein CSV-Import-Lauf im Status `uploaded`/`mapped`/`validated` (nicht abgeschlossen) und ein zweiter, frischer Lauf für die Gegenprobe; in der zweiten ein ebenfalls offener Kontrollimport.

**Laufumfang:** Beide Aufrufe mit `--facility` auf die erste Einrichtung begrenzen. Ohne den Filter verarbeitet das Kommando alle Einrichtungen und löscht auch deren alte Importdateien. Der begrenzte Lauf führt für die erste Einrichtung alle Schritte des Aufbewahrungslaufs aus, nicht nur die Import-Bereinigung.

**Code-Referenz:**
- `src/core/services/import_engine.py` (`cleanup_stale_import_jobs`, `STALE_DAYS = 7`)
- `src/core/management/commands/enforce_retention.py` — ruft `cleanup_stale_import_jobs(facility)` je Einrichtung im regulären Lauf mit auf.

**Schritte:**
1. In beiden Einrichtungen je einen Import-Lauf anlegen, nicht abschließen (weder Übernahme noch Abbruch), dazu den frischen Lauf in der ersten. IDs und Pfade der Quelldateien notieren.
2. Per DB-Backdate `created_at` des Laufs in der ersten Einrichtung und des Kontrollimports in der zweiten auf mehr als 7 Tage zurückdatieren. Der frische Lauf bleibt unverändert.
3. `python src/manage.py enforce_retention --dry-run --facility "<Einrichtungsname>"` ausführen — Lauf und Quelldatei bleiben unverändert. Der Trockenlauf ruft die Import-Bereinigung nicht auf und gibt keinen Hinweis zum Import-Lauf aus.
4. `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` (ohne `--dry-run`) ausführen — Ausgabe enthält `Cleaned up N stale import job(s) for '<Einrichtungsname>'.`
5. Lauf in der DB / unter `/import/<uuid>/` erneut prüfen; Quelldatei auf der Platte prüfen.
6. Den frischen (< 7 Tage alten) Lauf gegenprüfen — bleibt unangetastet.
7. Den Kontrollimport der zweiten Einrichtung gegenprüfen — Status unverändert, Quelldatei weiterhin vorhanden.

**Erwartetes Ergebnis:**
- Der liegengebliebene Lauf wird auf `aborted` gesetzt, seine verschlüsselte Quelldatei von der Platte entfernt.
- AuditLog-Eintrag `import_aborted` mit `detail.reason=stale`.
- Ein bereits abgeschlossener (committed/aborted) oder ein frischer Lauf bleibt unangetastet.
- Der Cleanup ist je Einrichtung gescopt — ein liegengebliebener Lauf einer anderen Facility wird von diesem Aufruf nicht angefasst.

**Offener Punkt:** Ob der Trockenlauf anstehende Import-Bereinigungen ankündigen soll, ist nicht entschieden (#3313). Schritt 3 belegt nur, dass er nichts verändert.

**DSGVO/Security-Note:**
- Art. 5 Abs. 1 lit. e (Speicherbegrenzung) — verhindert, dass abgebrochene/vergessene Import-Läufe unbegrenzt eine verschlüsselte Kopie roher Klientendaten auf der Platte halten.

**Status:** ☐ Offen

### D.STAT

#### DEV-STAT-03 — Snapshot via `python manage.py create_statistics_snapshots`

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Statistik | admin (CLI) | — | ⚪ | `test_statistics_snapshot.py` |

**Voraussetzung:** Mindestens 1 Monat Aktivitätshistorie

**Vorbereitung:**
- Shell mit Django-Env.

**Schritte:**
1. `python manage.py create_statistics_snapshots` ausführen.
2. Output prüfen.
3. In `/statistics/` neuen Snapshot-Eintrag suchen.
4. Erneut ausführen — Idempotenz prüfen.

**Erwartetes Ergebnis:**
- Stdout dokumentiert erstellten Snapshot pro Facility/Periode.
- DB enthält neuen Eintrag in `core_statisticssnapshot`.
- Wiederholter Lauf legt keine Duplikate an.

**DSGVO/Security-Note:**
- Snapshot speichert nur Aggregat-Werte (Art. 5 Datenminimierung).

**Status:** ☐ Offen

---

#### DEV-STAT-10 — Mobile-Stats (responsive Charts mit Chart.js)

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Statistik | leitung | C | ⚪ | `test_statistics_charts.py` |

**Voraussetzung:** Browser-DevTools mit iPhone-Profil. ENT-STAT-01.

**Vorbereitung:**
- Mobile-Viewport.

**Schritte:**
1. `/statistics/` aufrufen.
2. Charts beobachten beim Drehen (Portrait/Landscape).
3. Tap auf Chart-Datapoint → Tooltip prüfen.
4. Filter-Selectoren auf Mobile bedienen.
5. Im Browser eine große Grundschrift einstellen (Chrome: Einstellungen → Darstellung → Schriftgröße → „Sehr groß“, 24 px statt 16 px), `/statistics/` im Portrait-Viewport neu laden und die Kennzahlkarten prüfen. Danach die Schriftgröße zurückstellen.

**Erwartetes Ergebnis:**
- Charts skalieren auf Viewport-Breite.
- Achsenbeschriftung lesbar (ggf. rotiert).
- Tooltip auf Tap sichtbar (Touch-tauglich).
- Filter-Dropdown nutzt natives Mobile-UI.
- KPI-Karten stehen in zwei Spalten nebeneinander.
- Mit großer Grundschrift passen Zahlen und Beschriftungen in die Breite ihrer Karte, und die Seite rollt nicht seitlich.

**DSGVO/Security-Note:**
- Mobile-Cache: `Cache-Control: no-store` für Stat-Seite, da Aggregate auf Geräte-Ebene nicht persistiert werden sollen.

**Status:** ☐ Offen

### D.AUDIT

#### DEV-AUDIT-04 — Append-Only-Probe (DSGVO-Beleg Art. 5)

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Audit | admin (Shell) | — | ⚪ | `test_audit_append_only_e2e.py` |

**Voraussetzung:** PostgreSQL-Testdatenbank, mindestens ein AuditLog-Eintrag der ausgewählten Einrichtung und eine RLS-gefilterte Laufzeitrolle mit SELECT/UPDATE/DELETE-Rechten auf `core_auditlog`. Einrichtungs-UUID ersetzen; vor jedem Zugriff den RLS-Kontext in derselben DB-Verbindung setzen.

**Vorbereitung:**
- Terminal-Zugang. Aus dem Repository mit aktivierter virtueller Umgebung `python src/manage.py shell` startbar.

**Schritte:**
1. `python src/manage.py shell` ausführen.
2. In der Shell den Kontext setzen und einen vorhandenen Eintrag auswählen:
   ```python
   from django.db import connection
   from core.models.audit import AuditLog

   facility_id = "<Einrichtungs-UUID>"
   with connection.cursor() as cursor:
       cursor.execute(
           "SELECT set_config('app.current_facility_id', %s, false), set_config('app.is_super_admin', 'false', false)",
           [facility_id],
       )
   entry = AuditLog.objects.filter(facility_id=facility_id).first()
   assert entry is not None
   print(entry.pk)
   ```
3. `entry.action = "TAMPERED"; entry.save()` versuchen → `ValueError` erwarten.
4. `entry.delete()` versuchen → `ValueError` erwarten.
5. In einer eigenen `psql`-Verbindung derselben Laufzeitrolle `SET app.current_facility_id = '<Einrichtungs-UUID>';` und `SET app.is_super_admin = 'false';` ausführen. `SELECT id FROM core_auditlog WHERE id='<Eintrags-UUID>';` muss genau den in Schritt 2 ausgewählten Eintrag liefern.
6. `UPDATE core_auditlog SET action='X' WHERE id='<Eintrags-UUID>';` und `DELETE FROM core_auditlog WHERE id='<Eintrags-UUID>';` jeweils in einer eigenen Transaktion versuchen und anschließend `ROLLBACK` ausführen. Beide müssen die Trigger-Exception liefern.

**Erwartetes Ergebnis:**
- Schritt 3: `ValueError`: `AuditLog entries are append-only and cannot be updated.`
- Schritt 4: `ValueError`: `AuditLog entries are append-only and cannot be deleted.`
- Schritt 6: PostgreSQL-Exception: `AuditLog entries are immutable and cannot be modified or deleted.`; Änderungen werden zurückgerollt.
- `None`, kein sichtbarer Eintrag, `UPDATE 0`/`DELETE 0` oder lediglich fehlende SQL-Rechte belegen den Append-only-Trigger nicht; die Probe gilt dann nicht als bestanden.

**DSGVO/Security-Note:**
- **DSGVO-Beleg Art. 5 (Integrität & Vertraulichkeit):** Audit-Log ist gegen UPDATE/DELETE geschützt; dieser Test belegt keine Gerichtsfestigkeit.
- Append-Only ist mehrlagig: Django-Model-Override + PostgreSQL-Trigger (Defense-in-Depth).
- Ein App-Admin darf UPDATE/DELETE nicht durchführen; ein DB-Superuser könnte Trigger deaktivieren und gehört nicht zum App-Rechtemodell.

**Status:** ☐ Offen

---

#### DEV-AUDIT-07 — Cross-Facility-Isolation (RLS)

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Audit | admin (zwei Facilities) | C/F/S | ⚪ | `test_audit.py` |

**Voraussetzung:** zwei Facilities mit je eigenen Admin-Usern und je eigenen Audit-Einträgen.

**Vorbereitung:**
- Facility A: Admin-A loggt ein, erzeugt 5 Audit-Einträge.
- Facility B: Admin-B loggt ein, erzeugt 5 Audit-Einträge.

**Schritte:**
1. Als Admin-A in Facility A einloggen.
2. `/audit/` aufrufen — nur die 5 Audit-Einträge der Facility A sichtbar.
3. Versuch: `/audit/<uuid-von-facility-B>/` direkt aufrufen → 404 (RLS blockt).
4. Als Admin-B einloggen, gleicher Test umgekehrt.
5. SQL-Probe: in einer frischen `psql`-Verbindung als RLS-gefilterte Laufzeitrolle (kein Superuser/BYPASSRLS), ohne Einrichtungs-GUC und ohne Super-Admin-GUC lesen → 0 Audit-Einträge sichtbar (RLS-Default-Deny). Ein Lauf als DB-Admin belegt diesen Schutz nicht.

**Erwartetes Ergebnis:**
- Admin sieht ausschließlich Audit-Einträge der eigenen Facility.
- Direkt-URL auf fremde Facility → 404.
- RLS auf DB-Ebene aktiv (Defense-in-Depth, nicht nur Django-Filter).

**DSGVO/Security-Note:**
- **DSGVO Art. 32 (Mandantentrennung):** Audit-Log ist facility-gescoped via RLS.
- Auch ein kompromittierter Admin-Account kann nicht über Facility-Grenzen lesen.
- AuditLog-Tabelle in `DIRECT_TABLES` der RLS-Migration `0047_postgres_rls_setup.py` registriert; den heutigen Vergleich der Einrichtung als UUID setzt `0264_rls_facility_uuid_compare.py`.

**Status:** ☐ Offen

### D.DSGVO

#### DEV-DSGVO-Art17-03 — Auto-Anonymisierung mit k-Schwelle und sicherem Rückfall

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Compliance | admin | C/F/S | — | `src/tests/test_k_anonymization.py`, `src/tests/test_anonymize_residue.py` |

**DSGVO-Artikel-Zitat:** *Art. 17 — Tatsächliche Löschung oder Anonymisierung nach Ablauf der Aufbewahrungsfrist.*

**Code-Referenz:**
- `src/core/retention/anonymization.py` (`anonymize_clients`)
- `src/core/services/compliance/k_anonymization.py` (`is_k_anonymous`, `k_anonymize_client`; Schwelle aus Einrichtungs-Einstellungen)
- `src/core/management/commands/enforce_retention.py`

**Voraussetzung:** `retention_use_k_anonymization=True`, `k_anonymity_threshold=5`; mindestens fünf Personen im selben Bucket aus `age_cluster` und `contact_stage`, zusätzlich eine Person in einem Bucket mit weniger als fünf Mitgliedern. Je Person mindestens ein Ereignis, alle bereits soft-gelöscht, kein aktiver Hold.

**Code-Referenz:** `src/core/retention/anonymization.py` (`anonymize_clients`), `src/core/services/compliance/k_anonymization.py` (`is_k_anonymous`, `k_anonymize_client`).

**Schritte:**
1. In der lokalen Testdatenbank die Vorbedingungen anhand der Ereignisse (`is_deleted=True`) und Bucket-Mitgliedschaft prüfen. Ein altes `Client.created_at` reicht nicht.
2. `python src/manage.py enforce_retention --dry-run --facility "<Einrichtungsname>"` ausführen und Kandidatenzahl prüfen.
3. `python src/manage.py enforce_retention --facility "<Einrichtungsname>"` ausführen.
4. Personen, Ereignisse und Audit-Spur vergleichen.

**Erwartetes Ergebnis:**
- Im ausreichend besetzten Bucket: `k_anonymized=True`; Pseudonym und Notizen redigiert, Quasi-Identifikatoren für den Bucket bleiben erhalten.
- Unterbesetzter Bucket: harte Anonymisierung (`Gelöscht-…`), keine fälschliche k-Anonymitätszusage.
- Personen mit aktiven Ereignissen oder aktivem Hold werden nicht anonymisiert.
- Ereignisinhalte und personenbezogene Nebenbestände bleiben redigiert.
- Audit: `DELETE` mit Kategorie `client_k_anonymized` bzw. `client_anonymized`; kein erfundener `CLIENT_ANONYMIZED`-Eintrag mit `anonymization_run_id`.

**Status:** ☐ Offen

---

#### DEV-DSGVO-Art18-01 — Hold-Mechanismus blockiert Auto-Löschung

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Compliance | leitung | C/F/S | — | `test_retention_dashboard.py` |

**DSGVO-Artikel-Zitat:** *Art. 18 — Recht auf Einschränkung der Verarbeitung (z.B. bei Streit um Richtigkeit).*

**Code-Referenz:**
- `src/core/views/retention.py` (`RetentionHoldView`, `RetentionDismissHoldView`)
- `src/core/models/retention.py` (`LegalHold`)

**Voraussetzung:** ein fälliges, automatisch löschbares Ereignis bei „Nur Pseudonym“ mit ausstehendem Löschvorschlag: `occurred_at` älter als `retention_identified_days`, kein Hold, kein personenbezogener Art.-18-Sperrvermerk und kein sonstiger Schutz. In den Einstellungen der Einrichtung sind neue Holds für Ereignisse freigeschaltet (`legal_hold_event_enabled=True`, Voreinstellung); sonst fehlt „Hold setzen“ und die Anlage wird abgelehnt. Den Vorschlag mit `python src/manage.py enforce_retention --propose --facility "<Einrichtungsname>"` anlegen; in diesem Ablauf keinen Lauf ohne `--propose` oder `--dry-run` starten, er würde das Ereignis löschen. Ein Ereignis „Mit Zusatzangaben“ ohne Freigabe eignet sich nicht: der Trockenlauf zählt es mit, der echte Lauf überspringt es auch ohne Hold.

**Schritte:**
1. Mit `leitung` einloggen, `/retention/` nach dem Vorschlagslauf öffnen.
2. `python src/manage.py enforce_retention --dry-run --facility "<Einrichtungsname>"` ausführen und N aus `[dry-run] Would soft-delete N event(s) in total.` notieren. Der Trockenlauf gibt Summen aus, keine Liste einzelner Einträge; zwischen den Läufen keine anderen Daten ändern.
3. Am ausstehenden Vorschlag zu diesem Ereignis **„Hold setzen"** wählen, Begründung („Klient:in widerspricht Löschung") eingeben, „Ablaufdatum“ leer lassen und **„Hold erstellen"** klicken. Trockenlauf wiederholen: die Summe ist N − 1.
4. Hold aufheben. Trockenlauf wiederholen: die Summe ist wieder N.

**Erwartetes Ergebnis:**
- Hold blockiert Auto-Löschung dauerhaft, bis er aufgehoben wird.
- AuditLog: `LEGAL_HOLD` mit `detail.category = legal_hold_created` (Hold setzen) und `legal_hold_dismissed` (Hold aufheben).

**Aussagekraft:** Die Summenprobe belegt nur, dass der Hold das Ereignis aus der Zählung des Trockenlaufs nimmt und das Aufheben es zurückbringt. Die tatsächliche Sperrwirkung im echten Lauf belegt die Gegenprobe in [DEV-RET-05](#dev-ret-05--hold-auf-einzelnen-eintrag-setzen--auto-löschung-blockiert) (Schritte 6 bis 8).

**Abgrenzung:** Geprüft wird der Legal Hold (`LegalHold`). Der personenbezogene Art.-18-Sperrvermerk („Verarbeitung einschränken“, `Client.processing_restricted`, Audit-Aktion `PROCESSING_RESTRICTED` beim Setzen, `src/core/services/client/restriction.py`) ist ein eigener Mechanismus. Dieser Ablauf setzt ihn nicht und belegt seine Wirkung nicht.

**Status:** ☐ Offen

---

#### DEV-DSGVO-Art25-01 — RLS aktiv vor App-Logik

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Compliance | admin | — | — | `src/tests/test_rls.py` |

**DSGVO-Artikel-Zitat:** *Art. 25 — Datenschutz durch Technik („Privacy by Design").*

**Code-Referenz:**
- `src/core/migrations/0047_postgres_rls_setup.py`
- `src/core/migrations/0264_rls_facility_uuid_compare.py`
- `src/core/middleware/facility_scope.py`
- `src/tests/test_rls.py` (`EXPECTED_TABLES`)

**Migrations-Referenz:** `0047_postgres_rls_setup`, `0264_rls_facility_uuid_compare` (Einrichtungsvergleich als UUID), ggf. Folge-Migrationen für neue Tabellen.

**Voraussetzung:** Ein Stack mit getrennten Datenbankrollen, also `docker-compose.prod.yml` (ebenso `docker-compose.staging.yml`, `docker-compose.dev.yml` und `docker-compose.demo.yml`): Dort ist `postgres` der Superuser, und `deploy/postgres-init/01-app-role.sh` legt Laufzeit- und Admin-Rolle an. Der lokale Stack aus `docker-compose.yml` genügt nicht: Er hat keine Rolle `postgres`, und `anlaufstelle` ist dort selbst Superuser und umgeht RLS.

**Schritte:**
1. PostgreSQL Connect: `sudo docker compose -f docker-compose.prod.yml exec db psql -U postgres anlaufstelle`. Der Datenbankname ist der Wert von `POSTGRES_DB` aus der `.env`.
2. SQL: `SELECT tablename FROM pg_tables WHERE schemaname='public' AND rowsecurity=true;`
3. Verifizieren: alle Tabellen aus `EXPECTED_TABLES` (in `src/tests/test_rls.py`) sind RLS-aktiviert.
4. SQL: `SELECT relname, relforcerowsecurity FROM pg_class WHERE relrowsecurity;` — alle haben `FORCE ROW LEVEL SECURITY`.
5. SQL als Laufzeitrolle ohne Einrichtungswert: `SET ROLE anlaufstelle; SET app.current_facility_id TO ''; SELECT count(*) FROM core_client;` → 0 (keine Daten ohne Facility-Kontext). Der Rollenname ist der Wert von `POSTGRES_USER` aus der `.env`.

**Erwartetes Ergebnis:**
- RLS ist auf allen Tabellen aus `EXPECTED_TABLES` aktiv.
- Ohne gesetzten `app.current_facility_id` sieht die Laufzeitrolle keine Daten; `FORCE` gilt auch für die Tabelleneigentümerin. Superuser (`postgres`) und Rollen mit `BYPASSRLS` (Admin-Rolle) umgehen RLS, ein Lauf unter ihnen belegt den Schutz nicht.

**Status:** ☐ Offen

---

#### DEV-DSGVO-Art30-01 — Verarbeitungsverzeichnis-Template

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Compliance | admin | C/F/S | — | `test_dsgvo_package.py` |

**DSGVO-Artikel-Zitat:** *Art. 30 — Verzeichnis von Verarbeitungstätigkeiten.*

**Code-Referenz:**
- `src/core/management/commands/generate_dsgvo_package.py`
- `src/core/services/client/dsgvo_package.py`

**Voraussetzung:** Einrichtungs-Admin angemeldet und aktuelle Einrichtung ausgewählt; kein Sudo-Mode erforderlich.

**Schritte:**
1. `python src/manage.py generate_dsgvo_package --facility "<Einrichtungsname>" --output-dir /tmp/dsgvo-handtest` aus dem Repository mit aktivierter virtueller Umgebung ausführen (Einrichtungsname ersetzen) → erzeugt unter `/tmp/dsgvo-handtest` ein neues Verzeichnis `gdpr-package-…` mit sieben Markdown-Dateien mit Einrichtungsdaten; die Ausgabe nennt seinen Pfad.
2. Mit dem Einrichtungs-Admin einloggen, `/gdpr/` öffnen, ohne Sudo-Mode zu betreten.
3. **„Verarbeitungsverzeichnis"** herunterladen.
4. Inhalt prüfen:
   - Verarbeitungszwecke benannt (Soziale Beratung, Falldokumentation).
   - Rechtsgrundlage (Art. 6 Abs. 1 lit. e — öffentliches Interesse).
   - Datenkategorien aufgeführt.
   - Empfänger benannt (intern/extern).
   - Speicherdauer aus `settings.retention_*_days`.
   - TOMs verlinkt (siehe Art. 32-Template).

**Erwartetes Ergebnis:**
- Template ist vollständig, Facility-spezifisch gerendert.

**Erwarteter Audit-Eintrag:** Der Download heißt `verarbeitungsverzeichnis.md` und erzeugt genau einen Eintrag `EXPORT` mit `detail.document=processing-records`. Die Dokumentkennung ist englisch, der Dateiname deutsch (`DOCUMENTS` in `src/core/services/client/dsgvo_package.py`).

**Offener Punkt:** Der Verweis auf das TOM-Dokument ist reiner Text („Siehe separates TOM-Dokument.“). Ob „TOMs verlinkt“ einen anklickbaren Link verlangt, ist bei der fachlichen Prüfung zu entscheiden; das Soll ist bis dahin unverändert (#3313).

**Status:** ☐ Offen

---

#### DEV-DSGVO-Art32-02 — Encryption-at-Rest (Fernet)

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Compliance | — | — | — | `src/tests/test_encryption.py` |

**DSGVO-Artikel-Zitat:** *Art. 32 — Verschlüsselung als TOM.*

**Code-Referenz:** `src/core/services/file_vault/encryption.py` (`MultiFernet`, Key-Rotation)

**Voraussetzung:** `ENCRYPTION_KEYS` mit mindestens einem Schlüssel gesetzt.

**Schritte:**
1. Event anlegen und in ein Textfeld, dessen Feldvorlage als „Verschlüsselt“ gekennzeichnet ist, den Klartext „Vertraulich-XYZ" eintragen. Die UUID steht in der Adresse der Ereignisseite.
2. PostgreSQL Connect: `sudo docker compose -f docker-compose.prod.yml exec db psql -U postgres anlaufstelle`. Der Datenbankname ist der Wert von `POSTGRES_DB` aus der `.env`.
3. SQL: `SELECT field.key, field.value ->> 'value' AS token FROM core_event, jsonb_each(data_json) AS field WHERE core_event.id = '<uuid>' AND field.value ->> '__encrypted__' = 'true';` — eine Zeile je verschlüsseltem Feld. Die Spalte `data_json` enthält alle Felder des Ereignisses, Felder ohne Verschlüsselung stehen dort im Klartext und fehlen in dieser Abfrage.
4. Verifizieren: `token` des Feldes aus Schritt 1 ist ein **base64-Fernet-Token** (beginnt mit `gAAAAA`), nicht Klartext. Fehlt die Zeile, ist das Feld nicht verschlüsselt gespeichert und der Testfall rot.
5. In der Django-Shell (`sudo docker compose -f docker-compose.prod.yml run --rm maintenance shell`): `from core.models import Event; from core.services.file_vault import safe_decrypt; print(safe_decrypt(Event.objects.get(pk="<uuid>").data_json["<key aus Schritt 3>"]))` → Klartext sichtbar (Decrypt funktioniert).

**Erwartetes Ergebnis:**
- DB-Spalte enthält verschlüsselten Token.
- App-Layer entschlüsselt korrekt.

**Status:** ☐ Offen

---

#### DEV-DSGVO-Art32-04 — Passwort-Policy & Login-Lockout

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Compliance | — | C/F/S | — | `src/tests/test_auth.py` |

**DSGVO-Artikel-Zitat:** *Art. 32 — Schutz vor Brute-Force und schwachen Passwörtern.*

**Code-Referenz:**
- `src/anlaufstelle/settings/base.py` (`AUTH_PASSWORD_VALIDATORS`)
- `src/core/services/security/login_lockout.py`


**Schritte:**
1. Pwd-Wechsel-Versuch mit schwachem Passwort `12345678` → Fehler (zu kurz, < 12 Zeichen).
2. Pwd-Wechsel mit `password1234` → Fehler (Common-Password).
3. Pwd-Wechsel mit `Anlaufstelle2026!` → Erfolg.
4. Login mit `fachkraft` + falschem Pwd 11× hintereinander.
5. Nach 10. Versuch → Konto gesperrt (die Sperre hat keine eigene Audit-Aktion; sie wird aus den `LOGIN_FAILED`-Einträgen abgeleitet, ein Versuch mit richtigem Passwort gegen das gesperrte Konto schreibt `LOGIN_FAILED` mit `reason=locked`), weitere Versuche → 429.
6. Admin entsperrt: `python src/manage.py unlock "<Benutzername>"` (den tatsächlich gesperrten Account einsetzen).

**Erwartetes Ergebnis:**
- 12-Zeichen-Pflicht greift.
- Common-Password-Liste greift.
- Nach 10 Fehlversuchen: Lockout für 15 Min.

**Status:** ☐ Offen

---

#### DEV-DSGVO-Art33-34-01 — Breach-Detection-Command

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Compliance | admin | — | — | `src/tests/test_breach_detection.py`, `src/tests/test_breach_webhook_ssrf.py` |

**DSGVO-Artikel-Zitat:** *Art. 33 — Meldung an Aufsichtsbehörde binnen 72h. Art. 34 — Benachrichtigung der Betroffenen bei hohem Risiko.*

**Code-Referenz:**
- `src/core/services/compliance/breach_detection.py`
- `src/core/management/commands/detect_breaches.py`

**Voraussetzung:** Isolierte lokale Testumgebung mit `anlaufstelle.settings.test` und eigener Testdatenbank; `RATELIMIT_ENABLE=False` ist dort gesetzt. Breach-Schwellen stammen aus Django-Settings/Umgebung, nicht aus Einrichtungs-Einstellungen: `BREACH_FAILED_LOGIN_THRESHOLD=20` und `BREACH_DETECTION_WINDOW_MINUTES=60` sind die Standardwerte. Für diesen Fall diese wirksamen Werte bestätigen. Frischer aktiver Testaccount einer aktiven Einrichtung, kein Super-Admin, keine Fehlversuche und kein identisches Finding im Prüfzeitraum.

**Schritte:**
1. Die Login-POSTs gegen einen lokalen Server mit `anlaufstelle.settings.test` und der eigenen Testdatenbank absetzen. Die Login-View begrenzt im normalen Betrieb auf 5 POSTs/Minute je IP und 10/Stunde je Benutzername; deshalb für diese isolierte 20-Versuche-Probe das deaktivierte HTTP-Ratelimit der Test-Settings verwenden, niemals in Produktion. Für denselben bekannten Testaccount von derselben IP 20 Login-POSTs mit falschem Passwort innerhalb von 15 Minuten durchführen; jeweils prüfen, dass ein `LOGIN_FAILED` geschrieben wird. Die Kontosperre greift bei 10 Fehlversuchen je (User, IP) im 15-Minuten-Fenster; weitere Versuche während dieser Sperre zählen als `LOGIN_FAILED` mit. Auch ein korrektes Passwort gegen die aktive Sperre erzeugt einen mitgezählten Eintrag (`detail.reason=locked`).
2. In derselben Testumgebung `python src/manage.py detect_breaches --facility "<Einrichtungsname>" --settings=anlaufstelle.settings.test` (Name ersetzen; gleiche Testdatenbank, DB-Rolle mit RLS-Bypass) ausführen.
3. Output und Audit-Eintrag prüfen: `failed_login_burst` für den Testaccount mit `count=20` bei ausschließlich den 20 Fehlpasswörtern; ein zusätzlicher Versuch mit korrektem Passwort gegen die aktive Sperre erhöht `count` auf 21. In beiden Fällen gelten `threshold=20` und `window_minutes=60`; die Erkennung aggregiert pro bekanntem User, nicht über mehrere Konten.
4. Webhook-Konfiguration prüfen: SSRF-Whitelist greift (kein `http://localhost`-Webhook).

**Erwartetes Ergebnis:**
- Anomalie erkannt und protokolliert.
- Webhook-Notification ausgelöst (sofern konfiguriert).

**Erwarteter Audit-Eintrag:** `SECURITY_VIOLATION` mit `detail.kind=failed_login_burst`, sofern der konfigurierte Schwellwert erreicht ist und das Finding nicht bereits dedupliziert wurde.

**Status:** ☐ Offen

### D.SEC

#### DEV-SEC-RLS-05 — `app.current_facility_id`-Tampering

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Security | — | — | — | `src/tests/test_rls.py` |

**Code-Referenz:** `src/core/middleware/facility_scope.py`

**Voraussetzung:** Ein Stack mit getrennten Datenbankrollen wie in DEV-DSGVO-Art25-01; der lokale Stack aus `docker-compose.yml` genügt nicht. Beide Einrichtungen haben mindestens eine Person.

**Schritte:**
1. PostgreSQL Connect: `sudo docker compose -f docker-compose.prod.yml exec db psql -U postgres anlaufstelle`. Der Datenbankname ist der Wert von `POSTGRES_DB` aus der `.env`. `postgres` umgeht RLS, deshalb zuerst zur Laufzeitrolle wechseln und sie prüfen: `SET ROLE anlaufstelle; SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user;` → `f | f`. Der Rollenname ist der Wert von `POSTGRES_USER` aus der `.env`. Bei einem anderen Ergebnis gilt der Testfall als „nicht geprüft“. Alle weiteren Anweisungen in derselben Sitzung ausführen.
2. SQL: `SET app.current_facility_id TO '<facility-2-uuid>'; SELECT count(*) FROM core_client;` und `SELECT DISTINCT facility_id FROM core_client;` → mindestens eine Person, als einzige Einrichtung `<facility-2-uuid>`.
3. Erwartung: nur Personen aus Facility 2 sichtbar — gemäß RLS-Policy (basierend auf Session-Variable).
4. Test: Facility-1-Admin mit `SET app.current_facility_id TO '<facility-2-uuid>'` → kann er Facility-2-Daten sehen?
   - **Erwartung:** RLS-Policy sollte Owner-Check über `users.facility_id == app.current_facility_id` erzwingen — ggf. nicht direkt möglich, prüfen.

**Status:** ☐ Offen

---

#### DEV-SEC-RLS-07 — Cross-Facility DeletionRequest unsichtbar (Mandantentrennung)

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Security | fachkraft `miriam` + leitung `emma` (F1) + leitung `emma_1` (F2) | C | — | `test_rls.py` |

**Voraussetzung:** Seed mit zwei Einrichtungen (`--scale=medium`: F1 „Hauptstelle" mit `miriam`/`emma`, F2 „Zweigstelle Nord" mit `emma_1`); `emma` und `emma_1` haben das Recht „Löschbestätigung" (`can_confirm_deletion`, Seed-Default für Leitung).

**Code-Referenz:**
- `src/core/views/client_deletion.py` — `ClientDeleteRequestView` (Route `/clients/<uuid>/delete/`, `core:client_delete_request`).
- `src/core/views/event_deletion.py` — `DeletionRequestListView` (`/deletion-requests/`, `DeletionRequest.objects.for_facility(...)`) und `DeletionRequestReviewView` (`/deletion-requests/<uuid>/review/`, `core:deletion_review`, Objekt über `get_scoped_object`).
- `src/core/services/scoping.py` — `get_scoped_object` (Einrichtungsfilter auf `request.current_facility`).
- `src/core/middleware/facility_scope.py` — `request.current_facility` und `app.current_facility_id` für RLS.

**Schritte:**
1. F1: als `miriam` eine F1-Person öffnen → „Löschen beantragen" (`/clients/<uuid>/delete/`) → Begründung eingeben, absenden. UUID des neuen Antrags (`<F1-dr>`) notieren (Shell: `DeletionRequest.objects.latest("created_at").pk` oder Link in der Liste).
2. Positivkontrolle F1: als `emma` `/deletion-requests/` aufrufen → der Antrag steht in der Liste; `/deletion-requests/<F1-dr>/review/` liefert HTTP 200 mit Genehmigen/Ablehnen. **Nicht** entscheiden.
3. F2: als `emma_1` einloggen, `/deletion-requests/` aufrufen → Liste prüfen.
4. Als `emma_1` `/deletion-requests/<F1-dr>/review/` direkt aufrufen (GET), dann per POST Genehmigen versuchen (z. B. das Formular aus Schritt 2 mit `emma_1`-Session und deren CSRF-Token absenden).
5. Als `emma_1` `/clients/<F1-Person-uuid>/delete/` direkt aufrufen.
6. Nach Schritt 4: Status des Antrags und AuditLog prüfen (`DeletionRequest.objects.get(pk=<F1-dr>).status`, `AuditLog.objects.filter(target_type="DeletionRequest", target_id="<F1-dr>")`).
7. Pflicht — RLS-Probe in PostgreSQL (`psql`) mit einer Rolle ohne Superuser und ohne BYPASSRLS, z. B. der Laufzeitrolle der App (nicht der Admin-/Migrationsrolle); die Webproben aus Schritt 3–5 bleiben auch ohne RLS grün, weil die Views selbst nach Einrichtung filtern. Die Anweisungen der Reihe nach in **einer** Sitzung ausführen:
   1. Rolle prüfen: `SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user;` → `f | f`.
   2. Tabellenflags prüfen: `SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = 'core_deletionrequest';` → `t | t`.
   3. F2-Kontext setzen: `SELECT set_config('app.is_super_admin', 'false', false), set_config('app.current_facility_id', '<F2-uuid>', false);`
   4. F2-Probe: `SELECT count(*) FROM core_deletionrequest WHERE id = '<F1-dr>';` → `0`.
   5. F1-Kontext setzen: `SELECT set_config('app.is_super_admin', 'false', false), set_config('app.current_facility_id', '<F1-uuid>', false);`
   6. F1-Positivkontrolle: `SELECT count(*) FROM core_deletionrequest WHERE id = '<F1-dr>';` → `1`.

**Erwartetes Ergebnis:**
- Schritt 2 (Positivkontrolle): HTTP 200 auf genau derselben Route. **Liefert schon `emma` 404, ist der Testfall ungültig** (Route oder Antrag falsch) — der 404 aus Schritt 4 belegt dann keine Mandantentrennung.
- Schritt 3: Liste zeigt nur F2-Anträge, kein F1-Eintrag.
- Schritt 4: GET und POST liefern HTTP 404, niemals 200 mit fremden Daten. Liefert die Route für `emma_1` 200 oder zeigt Inhalte des F1-Antrags, ist der Testfall rot.
- Schritt 5: HTTP 404 (`get_scoped_object(Client, …)`), kein Antragsformular für eine fremde Person.
- Schritt 6: Status bleibt `pending`; kein `deletion_approved`- oder `deletion_rejected`-Eintrag von `emma_1`.
- Schritt 7: Rolle `f | f`, Tabellenflags `t | t`, F2-Kontext `0`, F1-Kontext `1`. Sieht der F2-Kontext die Zeile oder ist eines der Tabellenflags `f`, ist der Testfall rot (RLS-Policy fehlt oder ist nicht erzwungen). Liefert die Rollenprüfung nicht `f | f`, liefert die F1-Positivkontrolle nicht `1` oder ist Schritt 7 nicht ausführbar (kein `psql`-Zugang, keine Rolle ohne BYPASSRLS), ist der Testfall „nicht geprüft", nicht bestanden — die Schritte 2–6 allein belegen nur den Einrichtungsfilter der Views.

**Code-Beleg:** Unit-Tests `TestDeletionEdgeCases::test_facility_scoping_prevents_cross_facility_review` (`src/tests/test_deletion_requests.py`, 404 auf `core:deletion_review` für eine Leitung der zweiten Einrichtung), `TestDeletionRequestRLSIsolation::test_deletion_request_invisible_across_facility` (`src/tests/test_rls.py`, RLS unter `rls_test_role`), `TestRlsDeletionProbeRunsAsWritten::test_documented_sql_separates_facilities` (`src/tests/test_manual_matrix_rls_probe.py`, führt die SQL-Anweisungen aus Schritt 7 wörtlich unter `rls_test_role` aus), `test_cross_facility_is_404` (`src/tests/test_deletion_request_withdraw.py`).

**DSGVO/Security-Note:**
- Art. 5 Abs. 1 lit. f (Integrität & Vertraulichkeit) + Art. 32 (TOM). RLS-Layer auf `core_deletionrequest` muss FORCE-aktiv sein, App-Filter zusätzlich.

**Status:** ☐ Offen

---

#### DEV-SEC-RLS-08 — Cross-Facility RectificationRequest unsichtbar (Mandantentrennung)

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Security | leitung (F1) + emma_1 (F2) | C | — | `test_rectification_model.py::TestRectificationRequestRLSIsolation` |

**Voraussetzung:** zwei Facilities mit jeweils mindestens einem offenen `RectificationRequest`.

**Code-Referenz:**
- `src/core/views/rectification.py` — Listen-/Review-Views.
- `src/core/models/rectification.py` (`RectificationRequest.objects`-Manager, Facility-Scoping).
- Migration `0139_rls_rectificationrequest.py` — RLS-Policy.

**Schritte:**
1. F1: als `emma` einen Berichtigungsantrag für eine F1-Person anlegen (`/clients/<uuid>/rectification/new/`).
2. F2: als `emma_1` einloggen.
3. `/rectification/` aufrufen → Liste prüfen.
4. Direkt-URL des F1-Antrags aufrufen (`/rectification/<F1-uuid>/review/`) — Genehmigen/Ablehnen versuchen.
5. Optional in PostgreSQL, als Laufzeitrolle verbunden und geprüft wie in DEV-SEC-RLS-05, Schritt 1 (als `postgres` belegt die Abfrage nichts):
   1. Ohne Einrichtungswert: `SET app.current_facility_id TO ''; SELECT count(*) FROM core_rectificationrequest;` → `0`.
   2. Mit F2-Kontext: `SET app.current_facility_id TO '<F2-Einrichtung-uuid>'; SELECT count(*) FROM core_rectificationrequest WHERE facility_id = '<F1-Einrichtung-uuid>';` → `0`.
   3. Positivkontrolle mit F1-Kontext: `SET app.current_facility_id TO '<F1-Einrichtung-uuid>'; SELECT count(*) FROM core_rectificationrequest WHERE facility_id = '<F1-Einrichtung-uuid>';` → mindestens `1`.

**Erwartetes Ergebnis:**
- Liste zeigt nur F2-Anträge, kein F1-Eintrag.
- Direkt-URL liefert 404, niemals 200 mit fremden Alt-/Neu-Werten.
- AuditLog protokolliert keinen Zugriff auf den F1-Datensatz durch F2-User.

**DSGVO/Security-Note:**
- Art. 5 Abs. 1 lit. f (Integrität & Vertraulichkeit) + Art. 32 (TOM). Besonders sensibel, da die Review-Seite entschlüsselte Alt-/Neu-Werte anzeigt — ein RLS-Leck wäre hier ein direkter Klartext-Leak.

**Status:** ☐ Offen

---

#### DEV-SEC-MFA-03 — Recovery-Flow

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Security | fachkraft + admin | C/F/S | — | `test_mfa_scoping.py` |

**Schritte:**
1. Fachkraft hat alle Backup-Codes verloren + TOTP-App weg.
2. Admin entfernt MFA via `python manage.py shell` oder Admin-UI.
3. Fachkraft loggt sich neu ein → wird zu MFA-Setup geführt (falls `mfa_required=True`).
4. AuditLog: `MFA_RESET_BY_ADMIN`.

**Erwartetes Ergebnis:**
- Admin-Recovery möglich, vollständig auditiert.

**Status:** ☐ Offen

---

#### DEV-SEC-AUDIT-01 — Append-Only-Probe

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Security | admin | — | — | `src/tests/test_audit_signals.py`, `src/tests/test_audit_trigger.py` |

**Code-Referenz:** `src/core/models/audit.py` (`AuditLog.save()` raises on update, `delete()` raises)

**Schritte:** Die vollständige Probe [DEV-AUDIT-04](#dev-audit-04--append-only-probe-dsgvo-beleg-art-5) durchführen und deren Ergebnis hier referenzieren.

**Erwartetes Ergebnis:** Model-UPDATE und -DELETE sowie direktes SQL-UPDATE und -DELETE werden blockiert. Ein fehlender oder umgehbarer DB-Trigger ist ein Fehler, kein bestandener Fall.

**Status:** ☐ Offen

---

#### DEV-SEC-AUDIT-02 — Hash-Kette intakt

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Security | admin | — | — | `src/tests/test_audit_chain.py` |

**Code-Referenz:** `src/core/services/audit/chain.py` (`verify_chain`, `ChainResult`); `src/tests/test_audit_chain.py` (`TestTamperDetection.test_inplace_detail_mutation_breaks_chain`).

**Voraussetzung:** Lokale Testdatenbank mit mindestens einem verketteten Audit-Eintrag der ausgewählten Einrichtung; Shell-Verbindung mit passendem RLS-Kontext. Ein leerer QuerySet gilt nicht als erfolgreicher Integritätsnachweis.

**Schritte:**
1. Aus dem Repository mit aktivierter virtueller Umgebung `python src/manage.py shell` öffnen.
2. Einrichtungsname ersetzen und in der Shell ausführen:
   ```python
   from core.models import Facility
   from core.services.audit.chain import verify_chain

   facility = Facility.objects.get(name="<Einrichtungsname>")
   result = verify_chain(facility)
   print(result.ok, result.rows_checked, result.first_break_id)
   ```
3. Für die unveränderte Kette: `result.ok=True`, `result.rows_checked>0`, `result.first_break_id=None` erwarten.
4. Manipulationsprobe ausschließlich in der isolierten Testdatenbank durchführen: `.venv/bin/python -m pytest -x src/tests/test_audit_chain.py::TestTamperDetection::test_inplace_detail_mutation_breaks_chain -q`. Der Test umgeht den Immutability-Trigger gezielt im Testkontext und prüft nach der Manipulation `result.ok=False` und `result.first_break_id` gleich der manipulierten Eintrags-ID. Er benötigt PostgreSQL; ein Skip belegt den Schutz nicht.

**Erwartetes Ergebnis:**
- Hash-Kette erkennt die Manipulation; in der normalen DB bleibt der Append-only-Trigger aktiv.
- `verify_chain(facility)` liefert ein `ChainResult`, keinen booleschen Wert. Ein erster Bruch wird über `.first_break_id` gemeldet.

**Status:** ☐ Offen

---

#### DEV-SEC-ENC-01 — Re-Encrypt-Command

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Security | admin | — | — | `src/tests/test_encryption.py` |

**Code-Referenz:**
- `src/core/services/file_vault/encryption.py` (MultiFernet-Rotation)
- `src/core/management/commands/reencrypt_fields.py`

**Voraussetzung:** ENCRYPTION_KEYS mit 2 Schlüsseln (alt+neu).

**Schritte:**
1. `ENCRYPTION_KEYS=NEW_KEY,OLD_KEY` setzen (neuer Key zuerst → für Encrypt).
2. `python manage.py reencrypt_fields --dry-run` → zeigt geplante Verschlüsselungs-Updates.
3. `python manage.py reencrypt_fields` → re-encrypt aller verschlüsselten Felder mit NEW_KEY.
4. ENCRYPTION_KEYS bei `NEW_KEY,OLD_KEY` belassen: `reencrypt_fields` schlüsselt nur Datenbankfelder um, Dateianhänge bleiben mit OLD_KEY verschlüsselt.
5. App neu starten → Felder und Dateianhänge weiterhin lesbar.

**Erwartetes Ergebnis:**
- Key-Rotation ohne Datenverlust.
- Audit: `reencrypt_fields` schreibt keinen eigenen Audit-Eintrag; das Umschlüsseln der Dateianhänge (`reencrypt_files`) schreibt `FILE_REENCRYPTION_COMPLETED`.

**Status:** ☐ Offen

---

#### DEV-SEC-HEAD-01 — Header-Smoke gegen Prod-Mirror

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Security | — | — | — | `src/tests/test_security_headers_single_source.py` |

**Schritte:**
1. `curl -sI https://anlaufstelle-prod-mirror.example/` → alle Sicherheits-Header gesetzt.
2. `curl -sI -H "Origin: http://evil.example" https://...` → CORS-Antwort prüfen (kein `Access-Control-Allow-Origin: *`).
3. Browser-DevTools → Security-Panel → kein „mixed content".
4. Optional: securityheaders.com gegen Prod (extern).

**Erwartetes Ergebnis:**
- A+ bei securityheaders.com.
- Keine offenen CORS-Lecks.

**Status:** ☐ Offen

---

### D.OPS

> Refs #903: Ops-/Self-Hosting-Härtung. DSGVO-relevant über Art. 5 (Speicherbegrenzung) und Art. 32 (TOM) — werden aus Sektion C verlinkt, leben aber als LOKAL/SSH-Probes hier.

#### DEV-OPS-01 — DB-Rollen-Check (App NOSUPERUSER, kein BYPASSRLS; Admin BYPASSRLS)

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | admin | — | — | — |

**Code-Referenz:**
- `docker-compose.prod.yml` — Bootstrap/App/Admin-Rollen
- [`deploy/postgres-init/01-app-role.sh`](https://github.com/anlaufstelle/app/blob/main/deploy/postgres-init/01-app-role.sh)
- Prod-Pfad: #902 (docker-compose.prod auf gleiches Modell)

**Schritte:**
1. `sudo docker compose -f docker-compose.prod.yml exec db psql -U postgres anlaufstelle`. Der Datenbankname ist der Wert von `POSTGRES_DB` aus der `.env`; App-Rolle ist der Wert von `POSTGRES_USER`, Admin-Rolle der von `POSTGRES_ADMIN_USER`.
2. `\du` ausführen — App-Rolle und Admin-Rolle prüfen.
3. App-Rolle: `Attributes` enthält **nicht** `Superuser`, **nicht** `Bypass RLS`.
4. Admin-Rolle: `Attributes` enthält `Bypass RLS` (für Maintenance/Migrationen).
5. Optional per SQL: `SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN ('<app>', '<admin>');`.

**Erwartetes Ergebnis:**
- App-Rolle: `rolsuper=f`, `rolbypassrls=f`.
- Admin-Rolle: `rolbypassrls=t`.
- Bei Abweichung: Healthcheck/Compliance-Dashboard (#919) muss `critical` melden.

**Status:** ☐ Offen

---

#### DEV-OPS-02 — Backup-Frische (jünger als 24h)

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | admin | — | — | — |

**Code-Referenz:** `dev-ops/deploy/backup.sh` (dev-only), [`docs/ops-runbook.md`](https://github.com/anlaufstelle/app/blob/main/docs/ops-runbook.md)

**Schritte:**
1. SSH auf Host: `ssh <ssh-user>@dev.anlaufstelle.app`.
2. Backup-Verzeichnis prüfen (per Runbook): `ls -lh /var/backups/anlaufstelle/ | head`.
3. Neuestes Backup: `find /var/backups/anlaufstelle/ -mtime -1 -type f`.
4. Optional: Backup-Cron-Log einsehen (z.B. `journalctl -u anlaufstelle-backup` oder `/var/log/syslog`).

**Erwartetes Ergebnis:**
- Mindestens ein Backup jünger als 24 h.
- Dateigröße plausibel (≥ Vortagswert ± 30 %).
- Compliance-Dashboard (#919) zeigt `ok`.

**Status:** ☐ Offen

---

#### DEV-OPS-03 — Restore-Test gegen frische DB

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | Betreiber (root via SSH) + `super_admin` | C | — | — |

**Code-Referenz:** [`scripts/ops/restore-drill.sh`](https://github.com/anlaufstelle/app/blob/main/scripts/ops/restore-drill.sh), [`mark_restore_verified`](https://github.com/anlaufstelle/app/blob/main/src/core/management/commands/mark_restore_verified.py), [Compliance-Karte](https://github.com/anlaufstelle/app/blob/main/src/core/services/compliance/backup.py), [Ops-Runbook §6.6](https://github.com/anlaufstelle/app/blob/main/docs/ops-runbook.md#66-backup-restore-drill-refs-720-739)

**Voraussetzung:** Installation mit `docker-compose.prod.yml` (`db` läuft, `web` läuft und ist healthy), root-Zugang und ein vollständiger Backup-Satz aus `scripts/ops/backup.sh`: Dump, Medienarchiv, Audit-Anker `audit_hwm-<Zeitstempel>.json` und signiertes Manifest samt `.hmac`-Dateien. Ein Dump im Dev-Format (`dump-*.pgc.enc`) führt weder Anker noch Medien mit und genügt nicht. Der Satz muss mindestens einen AuditLog-Eintrag enthalten: Im Manifest `anlaufstelle_<Zeitstempel>.manifest` steht `table_core_auditlog=` mit einem Wert ≥ 1. Bei leerem AuditLog kann der Drill den Immutability-Trigger nicht auslösen, meldet `NICHT PRUEFBAR - Schritt 5: core_auditlog ist leer …`, endet mit `DRILL OFFEN` und Exit-Code 1 und schreibt keinen `RESTORE_VERIFIED`-Eintrag. Für den Browser-Teil ein Konto mit Rolle `super_admin` (auf Seed-Installationen: `superadmin`); `admin` ist `facility_admin` und erhält auf `/system/compliance/` HTTP 403.

**Schritte:**
1. SSH auf den Host der Installation. In `$BACKUP_HOST_DIR/daily/` den Satz wählen und seinen Zeitstempel notieren (`anlaufstelle_<Zeitstempel>.sql.gz.enc`).
2. Drill als root starten: `sudo bash /opt/anlaufstelle/scripts/ops/restore-drill.sh --prod --timestamp <Zeitstempel>` (andere Installationspfade: `COMPOSE_DIR`, siehe Runbook). Der Drill legt seine Wegwerf-DB `anlaufstelle_drill_<pid>` selbst an (Zeile `Schritt 1: Wegwerf-DB anlaufstelle_drill_<pid> angelegt`) und versucht beim Beenden, sie zu entfernen. Ein Fehler beim Entfernen wird dabei nicht gemeldet und ändert den Exit-Code nicht; deshalb Schritt 4. Keine Test-DB von Hand anlegen und nichts per `pg_restore` oder `psql` einspielen: Dabei entsteht kein `RESTORE_VERIFIED`-Eintrag.
3. Ausgabe und Exit-Code festhalten.
4. Entfernung der Wegwerf-DB kontrollieren, im Installationsverzeichnis: `sudo docker compose -f docker-compose.prod.yml exec -T db psql -U postgres -d postgres -Atc "SELECT datname FROM pg_database WHERE datname LIKE 'anlaufstelle_drill_%';"` (abweichender Superuser: `POSTGRES_SUPERUSER`).
5. Im Browser (Chromium) als `super_admin` `/system/compliance/` öffnen, Gruppe „Backup“, Karte „Restore-Test“.

**Erwartetes Ergebnis:**
- Exit-Code 0, Abschlusszeile `Drill erfolgreich abgeschlossen — Restore verifiziert und dokumentiert.`
- Manifest: `Schritt 0: Zeilenzahl-Manifest authentifiziert (…)`.
- Zählwerte: `core_facility`, `core_client`, `core_event`, `core_workitem`, `core_auditlog` und `core_attachment` mit `Restore` gleich `Manifest`, danach `Schritt 3b: Vollstaendigkeits-Guard gegen Manifest bestanden`.
- Anker: `Schritt 2b: Audit-HWM-Signatur verifiziert und gegen restaurierte Kette geprueft (audit_hwm-<Zeitstempel>.json)`. Schritt 2b läuft nach 3b.
- Medien: `Schritt 6: Medien …_media.tar.gz.enc: N Dateien, M Bytes, HMAC ok`. Die Zeile `INFO - Schritt 6: Kein passendes Medien-Archiv …` (DB-only-Satz) erfüllt diesen Fall nicht, auch wenn der Drill damit grün enden kann.
- Bereinigung: Die Abfrage aus Schritt 4 listet `anlaufstelle_drill_<pid>` dieses Laufs nicht mehr. Eine verbliebene Wegwerf-DB ist ein Befund; sie enthält restaurierte Echtdaten und wird nach Rücksprache von Hand entfernt.
- Nachweis: `Schritt 7: Restore-Test im AuditLog dokumentiert (mark_restore_verified)`. Bei Exit-Code 1 oder 2 gilt der Fall nicht als bestanden.
- Anzeige: Status „OK“, Text „Letzter Test vor 0 Tagen.“, darunter „Letzter Restore-Test: JJJJ-MM-TT; Umfang: Medien geprüft; Notiz: Restore-Drill JJJJ-MM-TTThh:mmZ gegen anlaufstelle_<Zeitstempel>.sql.gz.enc -> anlaufstelle_drill_<pid>“. Datum und Notiz gehören zu diesem Lauf; eine ältere grüne Karte genügt nicht.
- Aussage des Nachweises: „Medien geprüft“ heißt, dass zu jedem Anhang der wiederhergestellten Datenbank die Datei im Medienarchiv lag. „keine Anhänge im Satz“ ist ebenfalls grün, belegt aber keine Medien-Wiederherstellung und erfüllt diesen Fall nicht; dann einen Satz mit mindestens einem Anhang wählen (`table_core_attachment=` ≥ 1 im Manifest). „nicht angegeben“ steht bei älteren oder ohne Umfang von Hand gesetzten Einträgen.
- **DSGVO-Beleg:** Art. 32 Abs. 1 lit. c (Wiederherstellbarkeit).

**Status:** ☐ Offen

---

#### DEV-OPS-04 — Media-Volume Persistenz

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | admin | — | — | — |

**Code-Referenz:** [`docker-compose.prod.yml`](https://github.com/anlaufstelle/app/blob/main/docker-compose.prod.yml) — Volume `media`, im Container unter `/media` (`MEDIA_ROOT` ist `/media/media`).

**Schritte:**
1. In App: Datei hochladen (z.B. via Klient-Detail → Attachment).
2. SSH: Datei im Host-Volume sichtbar (`docker compose -f docker-compose.prod.yml exec web ls -lt /media/media/<Einrichtungs-UUID>`): verschlüsselt als `<uuid>.enc`.
3. `docker compose -f docker-compose.prod.yml restart web` ausführen.
4. Datei in App weiterhin abrufbar (Download-Link funktioniert).
5. `docker compose -f docker-compose.prod.yml down && docker compose -f docker-compose.prod.yml up -d`.
6. Datei nach erneutem Up immer noch da.

**Erwartetes Ergebnis:**
- Anhänge überleben Container-Restart und Stack-Restart.
- Volume ist im Compose als persistenter Named-Volume oder Bind-Mount konfiguriert.

**Status:** ☐ Offen

---

#### DEV-OPS-05 — collectstatic nach Image-Pull erfolgreich

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | admin | — | — | — |

**Code-Referenz:** `dev-ops/deploy/deploy-dev.sh` (dev-only) oder Entrypoint im App-Container.

**Schritte:**
1. Neues Image pullen: `docker compose -f docker-compose.prod.yml pull web`.
2. Stack hochfahren: `docker compose -f docker-compose.prod.yml up -d`.
3. Statics prüfen: `curl -I https://dev.anlaufstelle.app/static/css/styles.css` → 200.
4. Whitenoise-Manifest existiert: `docker compose -f docker-compose.prod.yml exec web ls staticfiles/staticfiles.json` oder Pendant.
5. App lädt im Browser ohne fehlende Assets (DevTools-Network).

**Erwartetes Ergebnis:**
- Statics werden nach Pull automatisch eingesammelt (Entrypoint oder Compose-Command).
- Keine 404-Spam in Caddy-Logs.

**Status:** ☐ Offen

---

#### DEV-OPS-06 — Migrations-Drift (`migrate --check`)

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | admin | — | — | — (lokale CLI-Prüfung) |

**Schritte:**
1. SSH: `docker compose -f docker-compose.prod.yml run --rm maintenance migrate --check` → Exit-Code 0.
2. `docker compose -f docker-compose.prod.yml run --rm maintenance makemigrations --check --dry-run` → keine ausstehenden Migrationen.
3. Optional `django_migrations`-Tabelle einsehen — neuestes Datum stimmt mit Code-Stand überein.

**Erwartetes Ergebnis:**
- Beide Checks Exit 0.
- Bei Drift: Deploy ist unvollständig — neu deployen oder manuell `migrate` ausführen.

**Status:** ☐ Offen

---

#### DEV-OPS-07 — Retention-Cron Output

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | admin | — | — | `src/tests/test_retention.py` |

**Code-Referenz:**
- [`src/core/management/commands/enforce_retention.py`](https://github.com/anlaufstelle/app/blob/main/src/core/management/commands/enforce_retention.py)
- Cron/systemd-Timer-Konfiguration im Runbook.

**Schritte:**
1. SSH: Cron-Log einsehen — `enforce_retention` lief in den letzten 24 h.
2. Letzter erfolgreicher Lauf: Audit-Eintrag `RETENTION_RUN_COMPLETED` in AuditLog vorhanden (nur nach einem vollständigen Lauf ohne Fehler und ohne Filter).
3. `docker compose -f docker-compose.prod.yml run --rm maintenance enforce_retention --dry-run` → zeigt aktuelle Pipeline.
4. Bei Fehlerfall: Das Kommando endet mit `CommandError` (Exit-Code ≠ 0) und schreibt **keinen** `RETENTION_RUN_COMPLETED`-Eintrag; die Begründung steht in der Ausgabe und in den Anwendungs-Logs.

**Erwartetes Ergebnis:**
- Cron läuft, Audit ist vollständig.
- Compliance-Dashboard (#919) zeigt Datum des letzten erfolgreichen Laufs.
- **DSGVO-Beleg:** Art. 5 Abs. 1 lit. e (Speicherbegrenzung).

**Status:** ☐ Offen

---

#### DEV-OPS-08 — Healthcheck unterscheidet ok/degraded/error

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | — | — | — | — (Unit: `src/tests/test_health.py`) |

**Code-Referenz:** Health-View (siehe `ENT-SYS-01`, `ENT-SYS-02`).

**Schritte:**
1. `curl -s https://dev.anlaufstelle.app/health/` → JSON mit Status `ok`.
2. ClamAV-Container stoppen: `docker compose -f docker-compose.prod.yml stop clamav`. (Lokal läuft der Dienst seit #1062 nur mit Profil — erst `docker compose --profile clamav up -d clamav`, dann stoppen. Auf dev/prod ist er unverändert profillos.)
3. Health-Endpoint erneut → erwartet `degraded` (App läuft, aber ClamAV down).
4. DB-Container stoppen: `docker compose -f docker-compose.prod.yml stop db`.
5. Health-Endpoint erneut → erwartet `error` und HTTP 503 (App nicht funktionsfähig).
6. Container wieder hochfahren, Status zurück auf `ok`.

**Erwartetes Ergebnis:**
- Drei Stufen sind unterscheidbar.
- Externes Monitoring (UptimeRobot o.ä.) kann auf `degraded` warnen statt erst auf hartem 5xx.

**Status:** ☐ Offen

---

#### DEV-OPS-09 — `export_facility` (Admin-DB-Rolle, Klartext-Datei wie Backup behandeln)

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | admin | — | — | `src/tests/test_facility_export.py` |

**Code-Referenz:**
- [`src/core/management/commands/export_facility.py`](https://github.com/anlaufstelle/app/blob/main/src/core/management/commands/export_facility.py)
- Schema-Referenz: [`docs/facility-export-schema.md`](../facility-export-schema.md)
- Betrieb: [`docs/ops-runbook.md`](../ops-runbook.md) § 3.5

**Voraussetzung:** Admin-DB-Rolle (`$POSTGRES_ADMIN_USER`/`$POSTGRES_ADMIN_PASSWORD`) verfügbar.

**Schritte:**
1. Ohne Admin-Rollen-Override ausführen: `docker compose -f docker-compose.prod.yml exec web python manage.py export_facility --facility "<Name>" --output /tmp/facility-export.json`.
2. Ueber den Admin-Maintenance-Pfad (Ops-Runbook § 3.5, dort auch das Anlegen von `exports` für UID 1000): `docker compose -f docker-compose.prod.yml run --rm -v "$PWD/exports:/exports" maintenance export_facility --facility "<Name>" --output /exports/facility-export.json --indent 2`.
3. Ausgabedatei sichten: `schema_version`, `facility`, `configuration`, `entities`.
4. `--no-file-hashes` einmal gegenprüfen: Laufzeit spürbar kürzer, `sha256`-Felder der Attachments sind `null`.
5. Facility per UUID **und** per Name aufrufen; mehrdeutigen Namen (zwei Facilities mit demselben Namen, falls vorhanden) und unbekannte UUID/Namen gegenprüfen.
6. Ausgabedatei danach sicher löschen (`shred`/`rm`) — sie enthält entschlüsselten Klartext.

**Erwartetes Ergebnis:**
- Schritt 1: Command bricht **fail-loud** ab (kein leerer/stiller Export ohne Bypass).
- Schritt 2: Export läuft durch, Datei ist vollständiges, schema-konformes JSON.
- Schritt 4: `--no-file-hashes` überspringt das SHA-256-Streaming über die entschlüsselten Anhänge.
- Schritt 5: unbekannte UUID/unbekannter Name → `CommandError`; mehrdeutiger Name → `CommandError` mit Hinweis auf Eindeutigkeit per UUID.
- **DSGVO-Hinweis (nicht automatisiert prüfbar):** die Ausgabedatei ist wie ein DB-Backup zu behandeln — nur auf verschlüsselte Ziele schreiben, Übergabe nur an Berechtigte.

**DSGVO/Security-Note:**
- Art. 20 (Datenübertragbarkeit) + Art. 32 (TOM: Admin-Rollen-Zwang verhindert versehentlichen Export mit RLS-Lücken).

**Status:** ☐ Offen

---

#### DEV-OPS-10 — Orphan-Storage-Cleanup schützt offene Import-Uploads

> 🔧 **LOKAL/SSH erforderlich.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Ops | admin | — | — | `test_file_vault.py::TestStorageOrphanCleanup`, `test_cleanup_orphan_storage_command.py` |

**Code-Referenz:**
- `src/core/management/commands/cleanup_orphan_storage_files.py`
- `src/core/services/file_vault/cleanup.py` (`cleanup_orphan_storage_files`)
- [`docs/ops-runbook.md`](../ops-runbook.md) § 3.1 — `.enc`-Dateien ohne `Attachment`-**und** ohne offenen `ImportJob`-Record gelten als Waise; ein offener `ImportJob.storage_filename` schützt die Datei, solange der Lauf nicht `committed`/`aborted` ist.

**Voraussetzung:** ein CSV-Import-Lauf im Status `uploaded`/`mapped`/`validated` (offen, Quelldatei liegt noch verschlüsselt vor).

**Schritte:**
1. Import-Lauf anlegen, **nicht** abschließen — Quelldatei-Pfad notieren (`MEDIA_ROOT/<facility>/imports/<uuid>.enc`).
2. Mit Admin-DB-Rolle ausführen: `docker compose -f docker-compose.prod.yml run --rm maintenance cleanup_orphan_storage_files`.
3. Quelldatei-Pfad erneut prüfen — noch vorhanden?
4. Denselben Lauf abschließen (Übernahme oder Abbruch) — `storage_filename` wird geleert.
5. Cleanup erneut ausführen.
6. Gegenprobe **ohne** Admin-DB-Rolle ausführen.

**Erwartetes Ergebnis:**
- Schritt 3: Datei ist **weiterhin vorhanden** — der offene `ImportJob` schützt sie, obwohl kein `Attachment`-Record existiert.
- Schritt 5: nach Abschluss des Laufs ist die (jetzt tatsächlich verwaiste, falls noch auf der Platte) Datei ein regulärer Löschkandidat.
- Schritt 6: Command bricht **fail-loud** ab, ohne Bypass sähe der Lauf 0 `ImportJob`-Zeilen und würde offene Uploads **aller** Einrichtungen fälschlich löschen (Refs #662, #1554, #1060).

**DSGVO/Security-Note:**
- Art. 5 Abs. 1 lit. e (Speicherbegrenzung) — der Guard verhindert zwei gegenläufige Fehler: verwaiste Dateien häufen sich (kein Cleanup) **oder** ein laufender Import verliert mitten im Wizard seine Quelldatei (zu aggressiver Cleanup).

**Status:** ☐ Offen

---

### D.PKG

> Refs #1058 (M2): Konfigurationspakete (YAML, Schema v1 und v2) lassen sich über `manage.py load_package` einspielen; die Fälle dieses Abschnitts prüfen diesen LOKAL/SSH-Pfad. In der Oberfläche gibt es zusätzlich **Verwaltung → Konfigurationspakete** (Katalog, Import mit Vorschau und Sicherung, Export; [`docs/packages.md`](../packages.md), Abschnitt „Pakete in der Oberfläche anwenden“); dafür enthält die Matrix keinen Handtestfall, die Abläufe deckt `test_config_packages.py` ab. Format, Loader-Semantik und Pflegeregeln: [`docs/packages.md`](../packages.md), Begründung: [ADR-037](../adr/037-konfigurationspakete-dynamische-felder.md).
>
> **Gemeinsame Voraussetzung für D.PKG:** Facility-UUID zur Hand (`python src/manage.py shell -c "from core.models import Facility; print(*Facility.objects.values_list('id', 'name'), sep='\n')"`) und eine Kopie von `src/core/packages/default.yaml` als Arbeitsdatei (z. B. `/tmp/paket.yaml`). Die produktive `default.yaml` dabei **nicht** verändern.

#### DEV-PKG-01 — `load_package --dry-run` schreibt nichts und meldet die geplanten Änderungen

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Konfigurationspakete | admin | — | — | `test_load_package_command.py`, `test_packages_loader.py` |

**Voraussetzung:** Geseedete Einrichtung (`make seed`), Arbeitskopie `/tmp/paket.yaml`. **Rolle:** lokal genügt die Entwicklungs-Rolle (Superuser); im Container-Stack braucht der Aufruf den Admin-Rollen-Override (`-e POSTGRES_USER=$POSTGRES_ADMIN_USER …`, siehe [`docs/packages.md` § 4](../packages.md)) — sonst bricht der Command mit der RLS-Meldung ab.

**Code-Referenz:**
- `src/core/management/commands/load_package.py` — CLI-Fassade, Report-Ausgabe, `CommandError`-Übersetzung.
- `src/core/packages/loader.py` — Dry-Run über internen Rollback-Sentinel (identischer Code-Pfad).

**Schritte:**
1. Ausgangslage herstellen: die noch **unveränderte** Arbeitskopie einmal ohne `--dry-run` einspielen. Der Seed lässt Zeitfenster und Schnellvorlagen des Katalogs aus; ohne diesen Lauf kann die Vorschau sie zusätzlich unter `angelegt` melden.
2. In `/tmp/paket.yaml` einen sichtbaren Wert ändern, z. B. `icon` des Typs `kontakt` auf `star` und `help_text` der Vorlage `dauer` auf „Dauer in Minuten (Test)".
3. `python src/manage.py load_package --file /tmp/paket.yaml --facility <uuid> --dry-run` ausführen; Ausgabe und Exit-Code (`echo $?`) notieren.
4. In der Shell prüfen, ob der Wert in der Datenbank tatsächlich unverändert ist (`DocumentType.objects.get(facility_id=…, slug="kontakt").icon`).

**Erwartetes Ergebnis:**
- Die Ausgabe beginnt mit „Dry-Run — es wird nichts geschrieben." und listet je Abschnitt (Feldvorlagen, Dokumentationstypen, Feldgruppen, Feldzuordnungen, Bedingungen, bei vorhandenen Einträgen auch Zeitfenster und Schnellvorlagen) `angelegt` / `aktualisiert` / `unverändert` mit Anzahl und Bezeichnern.
- `aktualisiert (1)` steht je einmal bei Feldvorlagen (`dauer`) und Dokumentationstypen (`kontakt`); alles andere steht unter `unverändert`.
- Exit-Code `0`, Abschlusszeile „Dry-Run abgeschlossen."
- Schritt 4: der Datenbankwert ist **unverändert** — der Dry-Run hat nichts geschrieben.

**Status:** ☐ Offen

---

#### DEV-PKG-02 — Zweiter Lauf ist vollständig `unverändert` (Idempotenz)

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Konfigurationspakete | admin | — | — | `test_load_package_command.py`, `test_packages_loader.py`, `test_seed.py` |

**Voraussetzung:** DEV-PKG-01 durchgeführt (Arbeitskopie mit den beiden geänderten Werten liegt bereit).

**Code-Referenz:**
- `src/core/packages/loader.py` — Diff vor dem Schreiben, `created`/`updated`/`unchanged` je Objektart.
- `src/core/seed/doc_types.py` — derselbe Loader-Pfad wird vom Seed benutzt.

**Schritte:**
1. Anzahl der Dokumentationstypen und Feldvorlagen der Einrichtung notieren. `python src/manage.py load_package --file /tmp/paket.yaml --facility <uuid>` (ohne `--dry-run`) ausführen.
2. **Denselben** Befehl unverändert ein zweites Mal ausführen.
3. Stichprobe in der UI, **vor** dem Seed: unter `/config/document-types/` den Typ `kontakt` öffnen und bearbeiten. Das Formularfeld „Icon“ unter „Weitere Angaben“ enthält den mit Schritt 1 eingespielten Wert `star`; ohne Speichern verlassen. Die Typenliste hat keine Icon-Spalte.
4. `python src/manage.py seed` erneut laufen lassen (spielt `default.yaml` ein) und die Ausgabe auf Fehler prüfen.

**Erwartetes Ergebnis:**
- Schritt 1: `aktualisiert (1)` je bei Feldvorlagen (`dauer`) und Dokumentationstypen (`kontakt`), Abschlusszeile „Import abgeschlossen.", Exit-Code `0`.
- Schritt 2: **jeder** Abschnitt meldet `angelegt (0)` und `aktualisiert (0)` — alles steht unter `unverändert`. Das ist der Kernbeweis der Idempotenz.
- Schritt 4: der Seed läuft fehlerfrei durch und setzt `icon`/`help_text` wieder auf die Katalogwerte zurück (Rücksync — dokumentiert in `CONTRIBUTING.md` und [`docs/packages.md`](../packages.md)).
- Keine Duplikate: die Anzahl der Dokumentationstypen und Feldvorlagen der Einrichtung entspricht über alle Läufe der in Schritt 1 notierten. Zur Einordnung, Stand v0.99.14: `default.yaml` enthält 13 Typen und 28 Feldvorlagen; die geseedete Testeinrichtung hat einschließlich Dateibeispielen (`src/core/seed/attachments.py`) und Wissensschema (`src/core/services/knowledge_schema.py`) 16 Typen und 31 Feldvorlagen.

**Status:** ☐ Offen

---

#### DEV-PKG-03 — Fehlerfall: Paket wird komplett abgewiesen, nichts wird übernommen

> 🔧 **LOKAL/SSH erforderlich.** Dieser Case benötigt Server-Zugriff (`docker compose -f docker-compose.prod.yml run --rm maintenance <command>`, `psql`, oder lokale `manage.py`-Befehle). **Auf dev.anlaufstelle.app nur durch Tobias / per SSH auf dev-Server durchführbar.**

| Bereich | Rolle | Browser | Mobile | E2E |
|---------|-------|---------|--------|-----|
| Konfigurationspakete | admin | — | — | `test_load_package_command.py`, `test_packages_schema.py`, `test_packages_loader.py` |

**Voraussetzung:** DEV-PKG-02 durchgeführt; Anzahl der Dokumentationstypen und Feldvorlagen der Einrichtung vorher notiert.

**Code-Referenz:**
- `src/core/packages/schema.py` — Sammel-Validierung mit pfadgenauen Bezeichnern, Cross-Checks, Fach-Invarianten.
- `src/core/packages/loader.py` — Alles-oder-nichts (äußeres `atomic` + Savepoint je Objekt), Immutabilitäts-Prüfungen.

**Schritte:**
1. **Schema-Fehler:** in der Arbeitskopie beim Typ `kontakt` (`document_types[4]`) einen Tippfehler einbauen (`sort_oder: 0` statt `sort_order: 0`) und zusätzlich in dessen erstem `field_ref` eine Feldvorlage referenzieren, die es nicht gibt. Befehl ohne `--dry-run` ausführen.
2. Fehler beheben, stattdessen einen **Immutabilitäts-Konflikt** einbauen: `field_type` der Vorlage `dauer` von `number` auf `text` ändern **und** in derselben Datei ein neues, gültiges Feld ergänzen. Befehl erneut ausführen.
3. Anzahl der Dokumentationstypen/Feldvorlagen erneut zählen; prüfen, ob das in Schritt 2 ergänzte neue Feld angelegt wurde.
4. `schema_version` auf `3` setzen und den Befehl erneut ausführen (1 und 2 sind gültig).

**Erwartetes Ergebnis:**
- Schritt 1: Abbruch mit „Paket ungültig:" und **allen** Verstößen in einem Lauf, jeder mit YAML-Pfad (z. B. `document_types[4].sort_oder: Unbekannter Schlüssel.`, `document_types[4].field_refs[0].template_slug: Unbekannte Feldvorlage …`). Exit-Code ≠ 0, es wird **nichts** geschrieben. Ein `file`-Feld an einem `entity_type: client`-Typ ist zulässig ([ADR-039](../adr/039-owner-generische-dateianhaenge.md) §9) und kein Fehlerfall.
- Schritt 2: Abbruch mit „Import fehlgeschlagen — N Fehler, nichts wurde übernommen."; die Fehlerzeile nennt den Bezeichner `dauer` und „Feldtyp ist nach dem Anlegen unveränderlich (Bestand: 'number', Paket: 'text')". Der Report wird trotzdem ausgegeben.
- Schritt 3: die Zählungen sind **unverändert** — insbesondere wurde das neue, für sich gültige Feld **nicht** angelegt (Alles-oder-nichts, kein Teilstand).
- Schritt 4: Abbruch mit „Nicht unterstützte Schemaversion 3. Erwartet: 1 oder 2."
- Gegenprobe: nach Zurücksetzen der Arbeitskopie läuft der Import wieder sauber durch und meldet alles als `unverändert`.

**DSGVO/Security-Note:**
- Ein Paket ist unvertrauenswürdiger Fremd-Input, der Feld-Sensibilität und Verschlüsselungs-Flags setzt. Die strikte Validierung (unbekannte Schlüssel = Fehler) und die Unveränderlichkeit von `field_type`/`is_encrypted`/`entity_type`/`system_type` verhindern, dass ein Import ein sensibles Feld still in ein unverschlüsseltes umdeutet.

**Status:** ☐ Offen

---

Übersicht: pro Bereich, in welchen Browsern und auf Mobile getestet werden muss. `✓` = Pflicht, `⚪` = Stichprobe, `—` = nicht relevant.

| Bereich | Chromium | Firefox | Safari/WebKit | Mobile (iPhone) |
|---------|----------|---------|---------------|------------------|
| AUTH | ✓ | ✓ | ✓ | ⚪ |
| MFA | ✓ | ✓ | ✓ | ⚪ |
| ACCT | ✓ | ⚪ | ⚪ | ⚪ |
| SUDO | ✓ | ⚪ | ⚪ | — |
| PWA | ✓ | ⚪ | ✓ | ✓ |
| CLIENT | ✓ | ⚪ | ⚪ | ✓ |
| CASE | ✓ | ⚪ | ⚪ | ⚪ |
| EPI | ✓ | ⚪ | ⚪ | ⚪ |
| GOAL | ✓ | ⚪ | ⚪ | ⚪ |
| EVT | ✓ | ✓ | ⚪ | ✓ |
| ATT | ✓ | ✓ | ⚪ | ✓ |
| WI | ✓ | ⚪ | ⚪ | ✓ |
| DEL | ✓ | ⚪ | ⚪ | — |
| RET | ✓ | ⚪ | ⚪ | ⚪ |
| SRCH | ✓ | ⚪ | ⚪ | ✓ |
| ZS | ✓ | ⚪ | ⚪ | ✓ |
| HOV | ✓ | ⚪ | ⚪ | ✓ |
| STAT | ✓ | ⚪ | ⚪ | ⚪ |
| AUDIT | ✓ | ⚪ | ⚪ | — |
| DSGVO | ✓ | ⚪ | ⚪ | — |
| OFFL | ✓ | ⚪ | ✓ | ✓ |
| SYS | ✓ | ⚪ | ⚪ | — |
| HTMX-Toasts (siehe Anhang B) | ✓ | ✓ | ⚪ | ⚪ |

**Konvention:** Jeder Bereich wird **mindestens** in Chromium komplett durchgespielt. Firefox/Safari/Mobile-Stichproben (`⚪`) bedeuten: einmal pro Release prüfen, nicht jeden Test-Lauf.
