# Monitoring-Guide — der `/health/`-Endpoint

> **Zweck:** Den `/health/`-Endpoint operativ verstehen — welche Felder er liefert, welche HTTP-Status-Codes er setzt, was jeder Wert bedeutet und wie man Uptime-/Monitoring-Tools anbindet.
>
> **Code ist die Wahrheitsquelle.** Alle Feldnamen, Schwellen und Status-Codes sind gegen [`src/core/views/health.py`](../src/core/views/health.py) (View) und [`src/anlaufstelle/urls.py`](../src/anlaufstelle/urls.py) (Route `path("health/", HealthView.as_view(), name="health")`) verifiziert.

---

## Inhaltsverzeichnis

1. [Überblick](#1-überblick)
2. [Zwei Antwort-Tiefen: Liveness vs. Detail](#2-zwei-antwort-tiefen-liveness-vs-detail)
3. [HTTP-Status-Codes](#3-http-status-codes)
4. [Das `status`-Feld](#4-das-status-feld)
5. [Feld-Referenz](#5-feld-referenz)
6. [Beispiel-Antworten](#6-beispiel-antworten)
7. [Anbindung an Monitoring-Tools](#7-anbindung-an-monitoring-tools)
8. [Rate-Limit, Caching, Schwellen](#8-rate-limit-caching-schwellen)
9. [Abgrenzung: `/health/` vs. Compliance-Dashboard](#9-abgrenzung-health-vs-compliance-dashboard)

---

## 1. Überblick

`GET /health/` ist ein **auth-freier** JSON-Endpoint für Liveness- und Health-Monitoring. Er ist auch im Maintenance-Mode erreichbar ([ops-runbook §6.5a](ops-runbook.md): `/health/` steht auf der Whitelist). Die Antwort ist immer JSON; der HTTP-Status spiegelt die Liveness, das `status`-Feld die feinere Gesundheits-Bewertung.

Implementiert als `HealthView` (`django.views.View`), rate-limitiert auf **120 Requests/Minute pro IP** (`_health_ratelimit` in [`health.py`](../src/core/views/health.py)).

---

## 2. Zwei Antwort-Tiefen: Liveness vs. Detail

Der Endpoint liefert **zwei unterschiedlich umfangreiche Payloads** — abhängig davon, ob der Aufrufer als „intern" autorisiert ist (`_detail_authorized`, [`health.py`](../src/core/views/health.py), Refs #1024 A7.1):

| Aufrufer | Bekommt | Warum |
|---|---|---|
| **Anonym** (Default für externes Monitoring) | **Nur** `status` (+ HTTP-Code). **Keine** Subsystem- oder Detailfelder. In `status` fließen DB/Key, ClamAV und die RLS-Rollen-Posture ein. | Recon-Härtung: Feldnamen und Infrastrukturdetails bleiben verborgen. SMTP, Cache, Backup, Disk und `stale_jobs` werden anonym gar nicht geprüft, damit kein teurer Handshake-/Filesystem-Check pro Poll läuft. |
| **Intern / Token** | `status` **plus** Subsystemfelder (`database`, `virus_scanner`/`clamav`, `encryption_key`, `db_user_is_superuser`/`db_role_posture`) **und** Detailfelder (`version`, `cache`, `smtp`, `last_backup_age_hours`, `disk_free_pct`, `disk`, `disk_required`, `stale_jobs`). Der Gesamtstatus berücksichtigt zusätzlich diese Detailchecks. | Operatives Monitoring benötigt die Details und ihre Statuswirkung. |

> `database`, `virus_scanner`/`clamav` und `encryption_key` liegen hinter dem Token-Gate. Der **kritische** Effekt eines DB-/Encryption-Key-Ausfalls (HTTP 503), eines Scanner-Ausfalls und einer RLS-umgehenden Runtime-Rolle (`status: degraded`) bleibt auch anonym sichtbar — nur die Subsystem-*Feldnamen* selbst sind Token-only.

**Als „intern" gilt ein Aufrufer, wenn** entweder

- der Header `X-Health-Token` exakt dem konfigurierten `DJANGO_HEALTH_DETAIL_TOKEN` entspricht (Konstantzeit-Vergleich, [`settings/base.py`](../src/anlaufstelle/settings/base.py) → `HEALTH_DETAIL_TOKEN`), **oder**
- der Request eine **vollständig angemeldete** Session trägt: authentifiziert, kein offener zweiter Faktor und kein erzwungener Passwortwechsel ([`core/services/security/session_state.py`](../src/core/services/security/session_state.py)). Eine Session, die nur das Passwort geprüft hat, bekommt den anonymen Liveness-Payload — `/health/` ist von der 2FA-Erzwingung ausgenommen und gäbe sonst den Betriebszustand vor dem zweiten Faktor preis. Lässt sich die Anmeldung oder der zweite Faktor wegen eines Datenbankausfalls nicht prüfen, gilt der Aufrufer als nicht berechtigt und erhält HTTP 503 mit `{"status":"error"}`.

```bash
# Anonyme Liveness (externes Monitoring):
curl -s https://$DOMAIN/health/

# Detail-Payload für internes Monitoring (Token-Header):
curl -s -H "X-Health-Token: $DJANGO_HEALTH_DETAIL_TOKEN" https://$DOMAIN/health/
```

> Ist `DJANGO_HEALTH_DETAIL_TOKEN` **nicht** gesetzt, gibt es **keinen** Token-Pfad — Detailfelder sehen dann nur vollständig angemeldete Sessions. Externes Monitoring bleibt auf dem Liveness-Payload.

---

## 3. HTTP-Status-Codes

Nur **zwei** Codes — gesetzt ausschließlich durch die zwei *kritischen* Checks (DB + Encryption-Key):

| HTTP | Wann | Code-Beleg |
|---|---|---|
| **200 OK** | DB erreichbar **und** Encryption-Key-Roundtrip ok. Gilt auch bei `status: "degraded"` (siehe [§4](#4-das-status-feld)). | `HealthView.get` in [`health.py`](../src/core/views/health.py) mit dem Ergebnis von `_check_database` |
| **503 Service Unavailable** | DB nicht erreichbar, auch wenn sie erst während der Abfrage ausfällt, **oder** Encryption-Key-Roundtrip fehlgeschlagen. | `HealthView.get` mit `_check_database`, `_check_encryption_key` und den Fehlerpfaden für `DATABASE_OUTAGE_ERRORS`; vor der Ansicht `health_unavailable` |

> **Wichtig fürs Alerting:** Ein `degraded`-Zustand (z. B. ClamAV weg, Backup zu alt, Disk knapp) bleibt **HTTP 200**. Wer nur den HTTP-Code überwacht, **verpasst** degraded-Zustände — dafür **muss** das JSON-`status`-Feld ausgewertet werden ([§7](#7-anbindung-an-monitoring-tools)).

---

## 4. Das `status`-Feld

Das Top-Level-`status` ist die **feinere** Gesundheits-Bewertung. Drei Werte, hierarchisch (eine schärfere Stufe überschreibt nie eine mildere nach unten):

| `status` | Bedeutung | Auslöser | HTTP |
|---|---|---|---|
| `"ok"` | Alles im grünen Bereich. | Startwert, solange kein Check etwas anderes setzt. | 200 |
| `"degraded"` | Service funktioniert, aber eine **nicht-kritische** Komponente ist beeinträchtigt — zeitnah ansehen. | Anonym und intern: ClamAV nicht erreichbar oder DB-Runtime-Rolle umgeht RLS. Nur intern/Token zusätzlich: Cache-/SMTP-Fehler, Backup fehlt/ist älter als 48 h, Disk knapp/nicht messbar oder kritische `stale_jobs`. | **200** |
| `"error"` | Service effektiv unbenutzbar — **sofort** handeln. | DB nicht erreichbar **oder** Encryption-Key-Roundtrip fehlgeschlagen. | 503 |

Mechanik (aus [`health.py`](../src/core/views/health.py)): `status` startet auf `"ok"`; ein fehlgeschlagener kritischer Check setzt `"error"` + HTTP 503; ein beeinträchtigter unkritischer Check setzt `"degraded"` **nur, wenn status noch `"ok"` ist** (`if … and status == "ok"`) — ein bestehendes `"error"` wird also nie zu `"degraded"` heruntergestuft.

---

## 5. Feld-Referenz

Reihenfolge wie im Code. „Sichtbarkeit": **immer** = auch im anonymen Liveness-Payload; **Detail** = nur für interne/Token-Aufrufer.

### 5.1 Immer enthaltenes Feld (Liveness)

| Feld | Typ | Werte | Bedeutung | Setzt Status |
|---|---|---|---|---|
| `status` | string | `ok` / `degraded` / `error` | Gesamtbewertung (siehe [§4](#4-das-status-feld)); das **einzige** Feld im anonymen Payload. | — |

### 5.2 Detail-Felder (nur intern/Token)

Diese Felder liefert der Endpoint nur an interne/Token-Aufrufer. DB, Encryption-Key, ClamAV und DB-Rollen-Posture werden bei jedem Aufruf geprüft und wirken auch auf den anonymen `status`/HTTP-Code. Cache, SMTP, Backup, Disk und `stale_jobs` werden dagegen **nur** für interne/Token-Aufrufer ausgeführt und beeinflussen ausschließlich deren Gesamtstatus.

| Feld | Typ | Werte | Bedeutung | Setzt Status |
|---|---|---|---|---|
| `database` | string | `connected` / `unavailable` | Ergebnis von `SELECT 1` gegen die DB ([`_check_database`](../src/core/views/health.py)). | `unavailable` → **`error` + HTTP 503** |
| `virus_scanner` | string | `connected` / `unavailable` / `disabled` | ClamAV-Daemon-Ping, wenn `CLAMAV_ENABLED`. `disabled`, wenn ClamAV aus. | `unavailable` → **`degraded`** |
| `clamav` | string | `ok` / `error` / `disabled` | Redundanter Klartext-Indikator zu `virus_scanner` (gleiche Quelle). | (gleicher Auslöser wie `virus_scanner`) |
| `encryption_key` | string | `ok` / `error` | Fernet-Encrypt/Decrypt-**Roundtrip** ([`_check_encryption_key`](../src/core/views/health.py)). `error` = Schlüssel passt nicht zu den Daten → keine verschlüsselten Felder lesbar. | `error` → **`error` + HTTP 503** |
| `db_user_is_superuser` | bool \| null | `false` / `true` / `null` | Ist die DB-Rolle **dieser Verbindung** PostgreSQL-Superuser? ([`_query_runtime_role_posture`](../src/core/views/health.py), Refs #793). `null` = nicht ermittelbar (Nicht-PostgreSQL-Backend, Rolle nicht im Katalog, DB weg). | `true` → **`degraded`** |
| `db_role_posture` | string | `ok` / `bypasses_rls` / `unknown` | Zusammenfassung derselben Prüfung inkl. `rolbypassrls`: `bypasses_rls` = die Runtime umgeht Row Level Security (Superuser **oder** `BYPASSRLS`), `ok` = beides aus, `unknown` = nicht ermittelbar. | `bypasses_rls` → **`degraded`** |
| `version` | string | z. B. `vX.Y.Z` / `dev` | App-Version aus der ENV `APP_VERSION` (Fallback `dev`). | — |
| `cache` | object | `{"backend": "...", "status": "ok"\|"error"}` | Aktives Shared-Cache-Backend und Erreichbarkeits-Probe ([`_check_cache`](../src/core/views/health.py)). Refs #795. | siehe unten |
| `cache.backend` | string | `django.core.cache.backends.redis.RedisCache` / `...db.DatabaseCache` | Welches Backend `settings.CACHES['default']` tatsächlich auflöst. Macht den absichtlichen Rückfall auf den `DatabaseCache` sichtbar (gesetztes `REDIS_URL`, aber kein `redis`-Paket im Image — z. B. altes `APP_VERSION` mit neuem Compose-File). | — |
| `cache.status` | string | `ok` / `error` | Set/Get-Roundtrip gegen das konfigurierte Backend. `error` = Cache konfiguriert, aber nicht erreichbar → `django-ratelimit` zählt nicht mehr, der Bruteforce-Schutz auf Login/Sudo ist faktisch aus. Fällt der Cache erst nach dieser Probe aus, steht hier ebenfalls `error`; liegt er in der Datenbank, kann `database` dabei noch `connected` melden. | `error` → **`degraded`**; bei Datenbankausfall **`error`** (503) |
| `smtp` | object | `{"status": "...", "latency_ms"?: int}` | SMTP-CONNECT-Test ([`_check_smtp`](../src/core/views/health.py)). | siehe unten |
| `smtp.status` | string | `ok` / `unreachable` / `disabled` | `disabled` = Console/Locmem-Backend oder leerer Host. Konfigurationsquelle ist seit Django 6.1 `MAILERS['default']` (`BACKEND` und `OPTIONS['host']`/`OPTIONS['port']`), gespeist aus den unveränderten Umgebungsvariablen `EMAIL_HOST`/`EMAIL_PORT`. `unreachable` = Server antwortet nicht (Timeout 2 s) → Token-Invites/Passwort-Reset scheitern lautlos. | `unreachable` → **`degraded`** |
| `smtp.latency_ms` | int | nur bei `ok` | CONNECT-Latenz in Millisekunden. | — |
| `last_backup_age_hours` | float \| null | z. B. `12.4` / `null` | Alter der letzten Sicherung in `BACKUP_DIR`, abgeleitet aus [`last_backup_info`](../src/core/services/system/health.py) — **derselben** Funktion, aus der auch die Betriebsansicht `/system/` und die Compliance-Zeile ihren Backup-Zustand ziehen ([`_check_backup_signal`](../src/core/views/health.py) rechnet nicht selbst). `null` = kein Backup gefunden, `BACKUP_DIR` fehlt **oder** der Zeitstempel liegt in der Zukunft (dann `backup=future`; ein negatives Alter wird nie ausgeliefert). Im Compose-Stack wird die Host-Ablage read-only nach `BACKUP_DIR` gemountet (`BACKUP_HOST_DIR`, Refs #1872) — ohne diesen Mount bleibt der Wert dauerhaft `null`. | `> 48` → **`degraded`** (`BACKUP_CRITICAL_HOURS` in [`services/ops_thresholds.py`](../src/core/services/ops_thresholds.py)); `null` degradiert bei `backup_required=true` |
| `backup` | string | `ok` / `stale` / `missing` / `future` | Zusammenfassung des Backup-Signals: jung, älter als 48 Stunden, nicht vorhanden oder mit einem Zeitstempel in der Zukunft. `future` heißt: Das Alter ist **nicht messbar** (Systemuhr, Zeitsynchronisation oder Dateizeitstempel prüfen), `last_backup_age_hours` ist dann `null` (#2342). | `stale` und `future` immer, `missing` bei `backup_required=true` → **`degraded`** |
| `backup_required` | bool | `true` / `false` | Effektiver Schalter `HEALTH_BACKUP_REQUIRED`; Produktion ist standardmäßig `true`, lokale und E2E-Instanzen setzen ihn ausdrücklich auf `false`. | steuert die Degradierung bei `backup=missing` |
| `disk_free_pct` | float \| null | z. B. `42.0` / `null` | Freier Speicher auf `MEDIA_ROOT` in Prozent ([`_check_disk_free_pct`](../src/core/views/health.py)). `null` = Messung nicht möglich (Pfad fehlt oder ist nicht lesbar) und wird als `disk=unknown` zusammengefasst. | `< 10` → `disk=low`; `null` → `disk=unknown` |
| `disk` | string | `ok` / `low` / `unknown` | Zusammenfassung der Speicherplatzmessung: mindestens 10 % frei, unter 10 % frei oder nicht messbar. | `low` immer, `unknown` bei `disk_required=true` → **`degraded`** |
| `disk_required` | bool | `true` / `false` | Effektiver Schalter `HEALTH_DISK_REQUIRED` (`DJANGO_HEALTH_DISK_REQUIRED`); Produktion ist standardmäßig `true`, lokale und E2E-Instanzen setzen ihn ausdrücklich auf `false`. | steuert die Degradierung bei `disk=unknown` |
| `stale_jobs` | array\<string\> \| null | z. B. `[]` / `["breach_scan_last_run"]` | Keys der Hintergrundjobs (Backup, Retention, Audit-Ketten-Prüfung, Snapshots, Breach-Scan) mit Status `critical` laut [`cron_job_checks`](../src/core/services/compliance/__init__.py) ([`_check_stale_jobs`](../src/core/views/health.py)). Refs #1335. `null`, wenn die Datenbank während dieser Prüfung ausfällt. | nicht-leer → **`degraded`**; `null` → **`error`** (503) |

> **Zwei Sichten, bewusst getrennt (Refs #1872):** „Kein Backup gefunden" bleibt im Detailwert `last_backup_age_hours` als `null` erkennbar; in Produktion macht `backup=missing` den Gesamtstatus für Token-/interne Aufrufer jetzt zugleich `degraded`, während der anonyme Liveness-Payload unverändert bleibt. Die **Betriebsansicht** `/system/` bleibt ausführlicher und zeigt denselben Zustand als eigene Warnung mit Handlungshinweis ([`operations_job_checks`](../src/core/services/compliance/__init__.py)).

> **`stale_jobs` degradet nur bei `critical`, nicht bei `unknown`.** Ein Job, der auf einer frischen Installation noch nie gelaufen ist (`unknown`), fehlt bewusst in `stale_jobs` — sonst wäre jede frische Instanz sofort `degraded`. `warning`-Jobs (leicht überfällig) tauchen ebenfalls nicht auf; die volle Ampel je Job zeigt das Compliance-Dashboard ([§9](#9-abgrenzung-health-vs-compliance-dashboard)). Voraussetzung für ein sinnvolles Signal ist ein laufender Scheduler — im mitgelieferten Compose-Stack der `cron`-Sidecar, sonst Host-Cron/Timer ([ops-runbook §3](ops-runbook.md#3-cron-jobs)). Ohne ihn bleiben die Jobs dauerhaft `unknown`, nicht `critical`, und `stale_jobs` bleibt leer, obwohl nichts läuft.

> **`db_role_posture` misst die laufende Verbindung, nicht die `.env`.** `manage.py check_db_roles` (Refs #902) verifiziert, dass App- und Admin-Rolle mit dem richtigen Attributprofil im Katalog **existieren** — ob die Django-Runtime auch tatsächlich als die App-Rolle verbindet, sagt es nicht. Genau das prüft dieses Feld (`SELECT rolsuper, rolbypassrls … WHERE rolname = current_user`) und schließt damit die Selbst-Hosting-Falle aus #793: läuft die Runtime als Superuser, werden die RLS-Policies (Migration 0047/0084/0085) **still** umgangen — nichts schlägt fehl, die Facility-Isolation ist aber weg. Der Statuswechsel auf `degraded` ist deshalb auch anonym sichtbar; das konkrete Rollen-Detail steht nur im Token-Payload und im Log (`WARNING` in `core.views.health`). Behebung: [ops-runbook §9](ops-runbook.md) (Rollenmodell) bzw. [`scripts/initial-setup.sh`](../scripts/initial-setup.sh) bei der Erstinbetriebnahme. `unknown` degradet bewusst **nicht** (Fremd-Backends, kurzzeitige DB-Ausfälle sind bereits über `database` abgedeckt).

> **Was als Sicherung zählt, entscheidet `last_backup_info` — an einer Stelle für `/health/` und `/system/` (Refs #2291).** Gezählt wird ein vollständig veröffentlichter Satz: ein nicht leeres `*.manifest` mit `.hmac`-Sidecar, Satzkennung, Dump-Hash und den Zeilenzahlen der Pflichttabellen, dazu die daneben liegenden Artefakte. Geprüft wird nur ihre **Existenz**, nicht die Signatur und nicht die Hashes (der HMAC-Schlüssel liegt nicht im `web`-Container); Signatur und Hashes prüfen `backup.sh --verify` und `restore.sh`. Eine Dump-Datei ohne Manifest zählt nicht. Für Backup-Format und Restore siehe [ops-runbook §6.6](ops-runbook.md#66-backup-restore-drill-refs-720-739). Betreiber von Instanzen ohne Betriebs-Backups können `DJANGO_HEALTH_BACKUP_REQUIRED=false` setzen; `backup=missing` bleibt dann sichtbar, degradiert aber nicht.

---

## 6. Beispiel-Antworten

**Anonyme Liveness, alles ok (HTTP 200):**

```json
{
  "status": "ok"
}
```

> Der anonyme Payload enthält **nur** `status`. Er kann DB-/Key-Fehler, ClamAV-Ausfall und eine RLS-umgehende Runtime-Rolle anzeigen. Backup-, Disk-, Cache-, SMTP- und `stale_jobs`-Probleme erscheinen anonym nicht; dafür braucht es den Token-/Session-Payload.

**Intern/Token, alles ok (HTTP 200):**

```json
{
  "status": "ok",
  "database": "connected",
  "virus_scanner": "connected",
  "clamav": "ok",
  "encryption_key": "ok",
  "db_user_is_superuser": false,
  "db_role_posture": "ok",
  "version": "vX.Y.Z",
  "cache": {"backend": "django.core.cache.backends.redis.RedisCache", "status": "ok"},
  "smtp": {"status": "ok", "latency_ms": 38},
  "last_backup_age_hours": 9.7,
  "backup": "ok",
  "backup_required": true,
  "disk_free_pct": 41.3,
  "disk": "ok",
  "disk_required": true,
  "stale_jobs": []
}
```

**Degraded — Backup zu alt + SMTP weg (HTTP 200, intern):**

```json
{
  "status": "degraded",
  "database": "connected",
  "virus_scanner": "connected",
  "clamav": "ok",
  "encryption_key": "ok",
  "db_user_is_superuser": false,
  "db_role_posture": "ok",
  "version": "vX.Y.Z",
  "cache": {"backend": "django.core.cache.backends.redis.RedisCache", "status": "ok"},
  "smtp": {"status": "unreachable"},
  "last_backup_age_hours": 73.2,
  "backup": "stale",
  "backup_required": true,
  "disk_free_pct": 38.0,
  "disk": "ok",
  "disk_required": true,
  "stale_jobs": []
}
```

**Degraded — Scheduler ausgefallen (HTTP 200, intern):**

```json
{
  "status": "degraded",
  "database": "connected",
  "virus_scanner": "connected",
  "clamav": "ok",
  "encryption_key": "ok",
  "db_user_is_superuser": false,
  "db_role_posture": "ok",
  "version": "vX.Y.Z",
  "cache": {"backend": "django.core.cache.backends.redis.RedisCache", "status": "ok"},
  "smtp": {"status": "ok", "latency_ms": 38},
  "last_backup_age_hours": 9.7,
  "backup": "ok",
  "backup_required": true,
  "disk_free_pct": 41.3,
  "disk": "ok",
  "disk_required": true,
  "stale_jobs": ["backup_age", "breach_scan_last_run"]
}
```

**Error — DB weg, intern/Token (HTTP 503):**

```json
{
  "status": "error",
  "database": "unavailable",
  "virus_scanner": "disabled",
  "clamav": "disabled",
  "encryption_key": "ok",
  "db_user_is_superuser": null,
  "db_role_posture": "unknown"
}
```

**Error — DB weg, anonym (HTTP 503):**

```json
{
  "status": "error"
}
```

Ist die Datenbank schon zu Beginn der Anfrage nicht erreichbar, antwortet `/health/` auch mit gültigem `X-Health-Token` nur mit dieser knappen Form; ohne Datenbank läuft keine Health-Ansicht. Die Detailform oben erscheint nur, wenn die Datenbank erst während der Prüfung ausfällt. Für die Alarmierung zählen HTTP 503 und `status`.

> Die exakte Feld-Auswahl/Reihenfolge kann je nach Konfiguration (ClamAV an/aus, Token gesetzt/nicht, anonym vs. intern) variieren — maßgeblich bleibt [`health.py`](../src/core/views/health.py).

---

## 7. Anbindung an Monitoring-Tools

### 7.1 Zwei Überwachungsebenen

1. **Liveness (HTTP-Code):** Reicht für „lebt der Service?". Externe Uptime-Tools prüfen `GET https://$DOMAIN/health/` auf **HTTP 200**. Ein 503 oder Timeout → Alarm. Fehlende Backups und die übrigen Detailchecks sieht dieser anonyme Weg nicht.
2. **Health (Token + JSON-`status`):** Nötig für Backup, Disk, Cache, SMTP und `stale_jobs` sowie um jedes `degraded` zu sehen (bleibt HTTP 200!). `DJANGO_HEALTH_DETAIL_TOKEN` wird über die ausgelieferte Allowlist aus `.env` an `web` durchgereicht (siehe [Admin-Handbuch § 1](admin-guide.md#vollständige-umgebungsvariablen-referenz)). Das Tool sendet den Token und wertet den **Response-Body** aus.

### 7.2 Container-/Compose-Healthcheck

`/health/` ist der natürliche Docker-Healthcheck (zum ClamAV-Anteil siehe [Ops-Runbook § 7.3](ops-runbook.md#73-healthcheck)). Beispiel:

```yaml
healthcheck:
  test: ["CMD-SHELL", "python -c \"import json, urllib.request; ok = json.load(urllib.request.urlopen('http://localhost:8000/health/'))['status'] != 'error'; raise SystemExit(0 if ok else 1)\""]
  interval: 30s
  timeout: 10s
  retries: 3
```

Das Image enthält kein `curl`, und Gunicorn spricht im `web`-Container nur HTTP auf Port 8000 (TLS endet in `caddy`); der Check läuft deshalb mit Python gegen `http://localhost:8000/health/`. Bei HTTP ≥ 400 (DB-/Key-Ausfall, 503) löst `urlopen` einen Fehler aus → der Container wird `unhealthy`. **Achtung:** `degraded` (200) macht den Container **nicht** unhealthy — das ist gewollt (Last-Balancer soll den Pod bei ClamAV-Ausfall nicht rauswerfen), bedeutet aber, dass degraded-Zustände **separat** überwacht werden müssen. [`docker-compose.prod.yml`](../docker-compose.prod.yml) wertet denselben Response-Body aus: Nur `error` (HTTP 503) macht `web` `unhealthy`, `degraded` nicht.

Ein **externer** Prüfer (Uptime-Tool, Host-Skript) darf stattdessen `curl -fsS https://$DOMAIN/health/` gegen die öffentliche Adresse nutzen; das Beispiel mit `curl` gehört nicht in den `web`-Container.


### 7.3 Externes Tool mit Body-Matching (empfohlen)

Tools mit Keyword-/JSON-Assertion so konfigurieren, dass sie

- den Detail-Token mitschicken: Header `X-Health-Token: <DJANGO_HEALTH_DETAIL_TOKEN>` (sonst kein Backup-/Disk-/SMTP-Signal),
- auf `"status":"ok"` als **erwarteten** Body bestehen → jeder `degraded`/`error` löst Alarm aus,
- zusätzlich auf HTTP 200 prüfen.

So fangen `degraded`-Frühwarnungen (Backup-Lag, Disk knapp, SMTP weg, ClamAV weg) auf, bevor sie zu `error` eskalieren.

### 7.4 Was zusätzlich überwachen?

`/health/` deckt App-Liveness + die genannten Komponenten ab. **Nicht** abgedeckt und separat per Host-Monitoring (Hetzner/Node-Exporter) zu überwachen:

- **RAM/CPU des Hosts** (`/health/` misst nur Disk-frei auf `MEDIA_ROOT`).
- **Off-Site-Backup-Status** — `scripts/ops/backup.sh` signalisiert Off-Site-Fehler über Exit-Code/State-File/optionalen Sentry-Hook, **nicht** über `/health/` ([ops-runbook §6.6a](ops-runbook.md#66a-off-site-backup-sync-refs-738)).
- **Cron-/Timer-Erfolg** der Hintergrundjobs (Backup, Retention, Breach-Scan) im Detail — `/health/` zeigt mit `stale_jobs` nur ein grobes `critical`-Signal (Refs #1335), die volle Ampel je Job (inkl. `warning`/`unknown`) liefert erst das Compliance-Dashboard ([§9](#9-abgrenzung-health-vs-compliance-dashboard)).

---

## 8. Rate-Limit, Caching, Schwellen

| Aspekt | Wert | Quelle |
|---|---|---|
| Rate-Limit | **120 GET/min pro IP**, `block=True` (überschüssige Requests → HTTP 429) | [`health.py`](../src/core/views/health.py) (`_health_ratelimit`) |
| Detail-Cache-TTL | **15 s** — SMTP-CONNECT, Disk-Scan, Backup-Scan, Stale-Jobs-Scan werden gecacht, damit häufiges Polling nicht jedes Mal einen SMTP-Handshake + Filesystem-/DB-Scan auslöst | [`health.py`](../src/core/views/health.py) (`_DETAIL_CACHE_TTL_SECONDS`) |
| Backup-Warn-Schwelle | **48 h** → `degraded` (unverändert; entspricht `BACKUP_CRITICAL_HOURS`) | [`services/ops_thresholds.py`](../src/core/services/ops_thresholds.py) (Refs #1872) |
| Disk-Warn-Schwelle | **< 10 %** frei → `low` → `degraded`; Messung nicht möglich → `unknown` → `degraded`, wenn `HEALTH_DISK_REQUIRED=true` | [`health.py`](../src/core/views/health.py) (`DISK_WARN_PCT` und `_check_disk_free_pct`; Refs #2119) |
| SMTP-Timeout | **2 s** CONNECT | [`health.py`](../src/core/views/health.py) (`SMTP_TIMEOUT_SECONDS`) |
| Stale-Jobs-Schwelle | jeder Job mit `critical` → `degraded`. Die drei täglichen Jobs (Backup, Retention, Audit-Ketten-Prüfung) teilen seit Refs #1872 **eine** Regel: WARNING > 36 h, CRITICAL > 48 h (= 1,5 × / 2 × Laufintervall, [`services/ops_thresholds.py`](../src/core/services/ops_thresholds.py)); die stündlichen/monatlichen Jobs behalten ihre eigenen Schwellen in [`services/compliance/cron.py`](../src/core/services/compliance/cron.py) | `_check_stale_jobs` (Refs #1335) |
| DB-Rollen-Posture | `rolsuper` **oder** `rolbypassrls` auf `current_user` → `degraded`; **ungecacht** (ein indizierter Katalog-Lookup, billiger als der Cache-Table-Read) | `_query_runtime_role_posture` (Refs #793) |

> **Poll-Intervall sinnvoll wählen:** Bei 120/min ist ein Poll alle 30–60 s reichlich. Die 15-s-Cache-TTL bedeutet, dass Detailfelder bei sehr schnellem Polling bis zu 15 s alt sein können — für Backup-Alter/Disk-frei irrelevant.

---

## 9. Abgrenzung: `/health/` vs. Compliance-Dashboard

`/health/` ist der **Realtime-Liveness/Komponenten**-Check für Maschinen. Für die **Compliance-/Governance-Sicht** (inkl. eines robusteren Backup-Alters- und Restore-Test-Checks) gibt es das **Compliance-Dashboard** `/system/compliance/` (super_admin, Refs #919): es aggregiert 16 Prüfgruppen (DB-Rollen, App-Rolle ohne Superuser, **Backup-Alter**, ClamAV + Signatur, Retention-Cron, Retention-Konfiguration, Audit-Ketten-Prüfung, Statistik-Snapshots, Breach-Scan, **Restore-Test-Alter**, MFA-Quote, Genehmiger für Löschanträge, Genehmiger für den Aufbewahrungslauf, Migrationen, Versionen, kritische Audit-Events) mit `ok`/`warning`/`critical`/`unknown` — siehe [Ops-Runbook § 6.6](ops-runbook.md#66-backup-restore-drill-refs-720-739).

**Faustregel:** `/health/` für Uptime-/Pager-Alerting (Sekunden/Minuten), `/system/compliance/` für die periodische Betriebs-/Audit-Durchsicht (Tage). Für Totalverlust-Wiederherstellung: [disaster-recovery.md](disaster-recovery.md).
