#!/usr/bin/env bash
set -euo pipefail

# Backups hold Art. 9 data: files and directories this script creates carry no
# permission for others, whatever umask the caller (cron, sudo) has. Directories
# are 0750 so the web service can reach the manifest through the group; before
# the first backup file is written the umask drops to 077, so dump, media archive,
# audit anchor and .hmac signatures are 0600. Only the manifest is made 0640: the
# web service reads it for the "last backup" status.
umask 027

# Anlaufstelle Backup-Skript
# Erstellt verschlüsselte Backups (PostgreSQL + MEDIA_ROOT) mit Rotation
#
# Verwendung:
#   ./backup.sh            Backup erstellen mit Rotation (DB + Medien)
#   ./backup.sh --verify   Restore the latest DB dump into a temporary database and
#                          list the latest media archive. This is a sample, not a
#                          row-by-row comparison; the output states what was and
#                          what was not checked.
#
# Media backup (Refs #720): read MEDIA_ROOT (=/media/media) through web, then
# gzip and encrypt with the same BACKUP_ENCRYPTION_KEY as the database dump.
# The persistent media volume preserves attachments across container recreation.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# SCRIPT_DIR ist <repo>/scripts/ops — der Repo-Root (mit docker-compose.prod.yml)
# liegt ZWEI Ebenen darueber. Frueher loeste ein einfaches
# ``dirname "$SCRIPT_DIR"`` nur auf <repo>/scripts auf, wodurch COMPOSE_FILE ins
# Leere zeigte und jedes Backup sofort scheiterte (Refs #1336).
PROJECT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
COMPOSE_FILE="${PROJECT_DIR}/docker-compose.prod.yml"

# Fruehzeitiger, klarer Abbruch statt kryptischem docker-Fehler, falls die
# Pfadaufloesung daneben liegt oder das Skript verschoben wurde (Refs #1336).
if [[ ! -f "$COMPOSE_FILE" ]]; then
    echo "FEHLER: Compose-Datei nicht gefunden: ${COMPOSE_FILE}" >&2
    echo "  Erwartet im Repo-Root — liegt backup.sh unter <repo>/scripts/ops/?" >&2
    exit 1
fi

# A4.3: Encrypt-then-MAC-Helfer (backup_write_hmac / backup_verify_hmac).
# shellcheck source=scripts/ops/_backup_common.sh
source "${SCRIPT_DIR}/_backup_common.sh"
# Satz-/Manifestpruefung, geteilt mit restore.sh (Refs #2290, #2292).
# shellcheck source=scripts/ops/lib/backup-set.sh
source "${SCRIPT_DIR}/lib/backup-set.sh"
# Reads dotenv files as data, never as shell code.
# shellcheck source=scripts/ops/lib/env-file.sh
source "${SCRIPT_DIR}/lib/env-file.sh"

# check_file_modes <label> <file>...: no file may carry a permission for others,
# and only the manifest may be readable (not writable) by the group. Reports each
# violation on stderr and returns 1 if there is any. A file system with a default
# ACL can ignore the umask, so the result is checked, not assumed.
check_file_modes() {
    local label="$1" file mode forbidden checked=0 failed=0
    shift
    for file in "$@"; do
        mode="$(stat -c '%a' "$file")"
        forbidden=8#077
        if [[ "$file" == *.manifest ]]; then
            forbidden=8#027
        fi
        if (( 8#${mode} & forbidden )); then
            echo "ERROR: unexpected file mode ${mode} (owner only; the manifest may be group-readable; nothing for others): ${file}" >&2
            failed=1
        fi
        checked=$((checked + 1))
    done
    if [[ "$failed" -ne 0 ]]; then
        return 1
    fi
    echo "File modes checked (${label}): ${checked} files, only the manifest readable by the group, none accessible to others."
}

# .env laden falls vorhanden
if [[ -f "${PROJECT_DIR}/.env" ]]; then
    load_env_file "${PROJECT_DIR}/.env"
fi

# Host- und Container-Sicht sind absichtlich getrennt: BACKUP_DIR aus .env
# bezeichnet das read-only Mount-Ziel im Container. Dieses Host-Skript nutzt
# ausschliesslich BACKUP_HOST_DIR; relative Werte beziehen sich auf den
# Repo-/Compose-Root (Refs #2021, #2022).
BACKUP_HOST_DIR="${BACKUP_HOST_DIR:-${PROJECT_DIR}/backups}"
if [[ "$BACKUP_HOST_DIR" != /* ]]; then
    BACKUP_HOST_DIR="${PROJECT_DIR}/${BACKUP_HOST_DIR#./}"
fi

# Pflichtfelder prüfen
: "${POSTGRES_USER:?POSTGRES_USER nicht gesetzt}"
: "${POSTGRES_DB:?POSTGRES_DB nicht gesetzt}"
: "${BACKUP_ENCRYPTION_KEY:?BACKUP_ENCRYPTION_KEY nicht gesetzt}"
backup_require_real_key

# pg_dump muss als POSTGRES_ADMIN_USER (BYPASSRLS) laufen — sonst scheitert
# der Dump an FORCE ROW LEVEL SECURITY auf den Facility-Tabellen (Migrationen
# 0084/0085): die App-Rolle (NOBYPASSRLS) matcht ohne Session-GUC null Zeilen,
# pg_dump bricht ab und unter `set -euo pipefail` entsteht KEIN Backup.
# Fallback auf POSTGRES_USER fuer Alt-Setups ohne 2-Rollen-Modell (Review N4).
DUMP_USER="${POSTGRES_ADMIN_USER:-$POSTGRES_USER}"
export PGPASSWORD="${POSTGRES_ADMIN_PASSWORD:-${POSTGRES_PASSWORD:-}}"

# Der --verify-Zweig braucht CREATE/DROP DATABASE: beide App-Rollen sind
# NOCREATEDB (deploy/postgres-init/01-app-role.sh). Bootstrap-Superuser via
# Local-Socket-Trust im db-Container — wie scripts/ops/restore-drill.sh.
SU_USER="${POSTGRES_SUPERUSER:-postgres}"

# --verify: Letztes Backup in temporaere Datenbank wiederherstellen und pruefen
if [[ "${1:-}" == "--verify" ]]; then
    DAILY_DIR="${BACKUP_HOST_DIR}/daily"

    # Satzauswahl ueber das signierte Manifest (Refs #2292): Es ist der Marker
    # eines vollstaendig veroeffentlichten Laufs und bindet Dump, Medien und
    # Anker aneinander. Verify prueft damit exakt denselben Satz wie restore.sh
    # — kein Rueckfall auf lose oder fremde Einzelartefakte.
    # Kein "| head -n1": unter pipefail kann ein frueh schliessender Leser den
    # Schreiber mit SIGPIPE (Exit 141) beenden. mapfile liest die Liste ganz.
    mapfile -t MANIFEST_CANDIDATES < <(find "$DAILY_DIR" -maxdepth 1 -name "anlaufstelle_*.manifest" -type f 2>/dev/null | sort -r)
    LATEST_MANIFEST="${MANIFEST_CANDIDATES[0]:-}"

    if [[ -z "$LATEST_MANIFEST" ]]; then
        echo "FEHLER: Kein signiertes Backup-Manifest in ${DAILY_DIR} gefunden."
        exit 1
    fi

    SELECTED_TIMESTAMP="${LATEST_MANIFEST##*/}"
    SELECTED_TIMESTAMP="${SELECTED_TIMESTAMP#anlaufstelle_}"
    SELECTED_TIMESTAMP="${SELECTED_TIMESTAMP%.manifest}"
    CURRENT_TIMESTAMP="$(date +%Y-%m-%d_%H%M%S)"
    if [[ "$SELECTED_TIMESTAMP" > "$CURRENT_TIMESTAMP" ]]; then
        echo "WARNUNG: Ausgewaehlter Backup-Satz hat einen Zeitstempel in der Zukunft (moegliche Uhrzeit-Drift); er wird trotzdem geprueft." >&2
    fi

    LATEST_BACKUP="${LATEST_MANIFEST%.manifest}.sql.gz.enc"
    if [[ ! -f "$LATEST_BACKUP" ]]; then
        echo "FEHLER: Zum Manifest gehoerender DB-Dump fehlt: ${LATEST_BACKUP}"
        exit 1
    fi
    LATEST_MEDIA="$(backup_set_media_path "$LATEST_BACKUP")"

    echo "Verifiziere Backup-Satz: ${LATEST_MANIFEST##*/}"
    backup_set_load "$LATEST_MANIFEST"
    VERIFY_HWM_FILE="${DAILY_DIR}/audit_hwm-$(backup_set_timestamp_from_db_file "$LATEST_BACKUP").json"
    # Ein vorhandenes Archiv wird immer mitgeprueft — auch wenn das Manifest
    # keines bindet: dann ist es ein Fremdkoerper und der Lauf faellt durch.
    VERIFY_MEDIA_ARG=""
    if [[ -f "$LATEST_MEDIA" ]]; then
        VERIFY_MEDIA_ARG="$LATEST_MEDIA"
    fi
    backup_set_verify_artifacts "$LATEST_BACKUP" "$VERIFY_MEDIA_ARG" "$VERIFY_HWM_FILE"
    echo "Satzbindung bestaetigt (Satzkennung, Dump-Hash, gebundene Artefakte)."

    echo "Verifiziere DB-Backup: ${LATEST_BACKUP}"

    VERIFY_DB="anlaufstelle_verify_$$"

    # Aufraeum-Trap: temporaere DB bei Fehler oder Abbruch droppen
    cleanup() {
        echo "Raeume temporaere Datenbank '${VERIFY_DB}' auf..."
        if ! docker compose -f "$COMPOSE_FILE" exec -T db \
            psql -v ON_ERROR_STOP=1 -U "$SU_USER" -d postgres \
            -c "DROP DATABASE IF EXISTS \"${VERIFY_DB}\";"; then
            echo "ERROR: temporary verification database cleanup failed: ${VERIFY_DB}" >&2
            return 1
        fi
    }
    trap cleanup EXIT

    # Temporaere Datenbank erstellen
    echo "Erstelle temporaere Datenbank: ${VERIFY_DB}"
    if ! docker compose -f "$COMPOSE_FILE" exec -T db \
        psql -v ON_ERROR_STOP=1 -U "$SU_USER" -d postgres \
        -c "CREATE DATABASE \"${VERIFY_DB}\";"; then
        echo "ERROR: verification database preparation failed." >&2
        exit 1
    fi

    # A4.3: Integrität VOR dem Entschlüsseln prüfen.
    backup_verify_hmac "$LATEST_BACKUP"

    # Backup entschluesseln, entpacken und wiederherstellen
    echo "Stelle Backup in temporaere Datenbank wieder her..."
    if ! openssl enc -d -aes-256-cbc -pbkdf2 -pass env:BACKUP_ENCRYPTION_KEY \
        -in "$LATEST_BACKUP" \
        | gunzip \
        | docker compose -f "$COMPOSE_FILE" exec -T db \
            psql -v ON_ERROR_STOP=1 --single-transaction -U "$SU_USER" "$VERIFY_DB" > /dev/null; then
        echo "ERROR: verification import failed; the backup has not passed verification." >&2
        exit 1
    fi

    # RLS guard (Refs #1336): a dump taken under a NOBYPASSRLS role is valid
    # SQL but holds 0 rows of the FORCE-RLS tables. core_facility has no RLS and
    # would not reveal that, so four RLS-bound data tables are checked. The only
    # signal is "restore is empty while the live database has rows"; this is not
    # a row-count comparison, and the summary at the end says so.
    echo "RLS guard: checking that no RLS table is empty in the restore while the live database has rows..."
    RLS_VERIFY_TABLES=(core_client core_event core_workitem core_auditlog)
    VERIFY_FAILED=0
    for tbl in "${RLS_VERIFY_TABLES[@]}"; do
        if ! RESTORED_COUNT=$(docker compose -f "$COMPOSE_FILE" exec -T db \
            psql -v ON_ERROR_STOP=1 -U "$SU_USER" -d "$VERIFY_DB" -t -A \
            -c "SELECT COUNT(*) FROM ${tbl};" | tr -d '[:space:]') \
            || [[ ! "$RESTORED_COUNT" =~ ^[0-9]+$ ]]; then
            echo "ERROR: restored row count could not be checked for ${tbl}." >&2
            VERIFY_FAILED=1
            continue
        fi
        if ! LIVE_COUNT=$(docker compose -f "$COMPOSE_FILE" exec -T db \
            psql -v ON_ERROR_STOP=1 -U "$SU_USER" -d "$POSTGRES_DB" -t -A \
            -c "SELECT COUNT(*) FROM ${tbl};" | tr -d '[:space:]') \
            || [[ ! "$LIVE_COUNT" =~ ^[0-9]+$ ]]; then
            echo "ERROR: live row count could not be checked for ${tbl}." >&2
            VERIFY_FAILED=1
            continue
        fi
        if [[ "$LIVE_COUNT" =~ ^[0-9]+$ && "$LIVE_COUNT" -gt 0 && "$RESTORED_COUNT" -eq 0 ]]; then
            echo "FEHLER: ${tbl} — Backup 0 Zeilen, Live ${LIVE_COUNT}: Dump war RLS-leer (falsche Dump-Rolle?)."
            VERIFY_FAILED=1
        else
            echo "  OK ${tbl}: Restore=${RESTORED_COUNT} (Live=${LIVE_COUNT:-n/a})."
        fi
    done
    if [[ "$VERIFY_FAILED" -ne 0 ]]; then
        echo "FEHLER: Vollstaendigkeits-Guard fehlgeschlagen — Backup unvollstaendig oder nicht wiederherstellbar."
        exit 1
    fi
    echo "RLS guard passed: none of the ${#RLS_VERIFY_TABLES[@]} tables is empty in the restore while the live database has rows."

    # Medien-Backup integritaetspruefen — kein Restore noetig, nur tar-listen.
    # Existenz, Sidecar und Hash des Archivs hat die Satzpruefung oben bereits
    # erzwungen; hier bleibt der Inhaltstest. Bindet das Manifest keine Medien,
    # beschreibt es einen DB-only-Satz (Refs #2292).
    MEDIA_SUMMARY="no media archive bound by the manifest (database-only set), so no media were checked"
    if [[ -z "$BACKUP_SET_MEDIA_SHA256" ]]; then
        echo "INFO: Der Satz bindet kein Medien-Archiv (DB-only-Satz) — nichts zu pruefen."
    else
        echo "Verifiziere Medien-Backup: ${LATEST_MEDIA}"
        backup_verify_hmac "$LATEST_MEDIA"
        if ! FILE_COUNT=$(openssl enc -d -aes-256-cbc -pbkdf2 -pass env:BACKUP_ENCRYPTION_KEY \
            -in "$LATEST_MEDIA" \
            | gunzip \
            | tar -tf - | wc -l); then
            echo "ERROR: media archive verification failed." >&2
            exit 1
        fi
        if [[ "$FILE_COUNT" -lt 1 ]]; then
            echo "FEHLER: Medien-Backup enthaelt 0 Eintraege oder ist beschaedigt."
            exit 1
        fi
        echo "Medien-Backup ist gueltig: ${FILE_COUNT} Eintrag/Eintraege im Archiv."
        MEDIA_SUMMARY="media archive: HMAC and readable tar listing (${FILE_COUNT} entries)"
    fi
    echo
    # Cleanup is part of verification; do not claim success while it is failing.
    if ! cleanup; then
        trap - EXIT
        exit 1
    fi
    trap - EXIT
    echo "Verification summary (a sample, not a row-by-row comparison)"
    echo "  Checked:"
    echo "    - signed manifest and set binding (set id, dump hash, bound media archive and audit anchor)"
    echo "    - HMAC of the dump; the dump decrypts and restores into a temporary database"
    echo "    - RLS guard: ${RLS_VERIFY_TABLES[*]} are not empty in the restore while the live database has rows"
    echo "    - ${MEDIA_SUMMARY}"
    echo "  Not checked:"
    echo "    - row counts against the manifest or against the live database (only the RLS guard above)"
    echo "    - attachment rows against the files on disk, and the content of the media files"
    echo "    - audit chain and audit anchor"
    echo "  Exact comparison against the manifest (six tables): restore-drill.sh --prod"
    exit 0
fi

TIMESTAMP=$(date +%Y-%m-%d_%H%M%S)
DAILY_DIR="${BACKUP_HOST_DIR}/daily"
WEEKLY_DIR="${BACKUP_HOST_DIR}/weekly"
MONTHLY_DIR="${BACKUP_HOST_DIR}/monthly"

mkdir -p "$DAILY_DIR" "$WEEKLY_DIR" "$MONTHLY_DIR"

# Erfolgsmetadaten erst nach vollstaendig erzeugtem Satz veroeffentlichen
# (Refs #2291): Alle Artefakte entstehen in einem Arbeitsverzeichnis und werden
# erst am Ende in das Tagesverzeichnis verschoben — das signierte Manifest als
# letztes. Ein abgebrochener Lauf hinterlaesst dadurch KEIN Artefakt, das
# Health-/Compliance-Anzeige als frisches Backup lesen koennten.
WORK_DIR="${DAILY_DIR}/.in-progress-${TIMESTAMP}"
# Kein ``-p``: existiert das Arbeitsverzeichnis schon, laeuft ein zweiter
# Backup-Lauf derselben Sekunde — dann lieber hier abbrechen, als dessen
# Artefakte zu ueberschreiben.
if ! mkdir "$WORK_DIR" 2>/dev/null; then
    echo "ERROR: Arbeitsverzeichnis existiert bereits: ${WORK_DIR}"
    echo "  Laeuft ein zweiter Backup-Lauf? Sonst Rest eines hart abgebrochenen Laufs — Verzeichnis pruefen und entfernen."
    exit 1
fi
cleanup_work_dir() { rm -rf "$WORK_DIR"; }
trap cleanup_work_dir EXIT

# All directories exist (0750); every file from here on is for the owner only.
umask 077

BACKUP_FILE="${WORK_DIR}/anlaufstelle_${TIMESTAMP}.sql.gz.enc"
MEDIA_FILE="${WORK_DIR}/anlaufstelle_${TIMESTAMP}_media.tar.gz.enc"
MANIFEST_FILE="${WORK_DIR}/anlaufstelle_${TIMESTAMP}.manifest"

# The anchor is mandatory with the Compose default, including an unset or empty
# host variable. Export it from cron before publishing any backup set (Refs #2527).
DJANGO_AUDIT_HWM_PATH="${DJANGO_AUDIT_HWM_PATH:-/data/audit_hwm.json}"
HWM_FILE="${WORK_DIR}/audit_hwm-${TIMESTAMP}.json"
if ! docker compose -f "$COMPOSE_FILE" exec -T cron cat "$DJANGO_AUDIT_HWM_PATH" > "$HWM_FILE"; then
    echo "ERROR: Audit anchor at ${DJANGO_AUDIT_HWM_PATH} is missing or unreadable; backup aborted." >&2
    exit 1
fi
if [[ ! -s "$HWM_FILE" ]]; then
    echo "ERROR: Audit anchor at ${DJANGO_AUDIT_HWM_PATH} is empty; backup aborted." >&2
    exit 1
fi
echo "Audit anchor backed up: ${HWM_FILE}"

# Absoluter Referenzstand fuer den Restore-Drill. Der Drill vergleicht den
# Restore spaeter gegen diese Werte, nicht gegen eine moeglicherweise bereits
# aus demselben Backup aufgebaute Live-Datenbank. Signiert wird das Manifest
# erst nach Erzeugung aller Satzartefakte, damit es deren Kennung und Hashes
# kryptografisch bindet. Die Betriebsanleitung fordert fuer den Satz weiterhin
# Schreibruhe; das Manifest ersetzt keinen Snapshot ueber DB und Medien.
# Keep the exporting transaction open until all readers have finished.
coproc SNAPSHOT_DB {
    docker compose -f "$COMPOSE_FILE" exec -T -e PGPASSWORD db \
        psql -XqAt -v ON_ERROR_STOP=1 -U "$DUMP_USER" -d "$POSTGRES_DB" \
        -c 'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT pg_export_snapshot();' -f -
}
snapshot_pid=$SNAPSHOT_DB_PID
snapshot_input=${SNAPSHOT_DB[1]}
if ! IFS= read -r snapshot <&"${SNAPSHOT_DB[0]}" || [[ ! "$snapshot" =~ ^[0-9A-Fa-f]+-[0-9A-Fa-f]+-[0-9]+$ ]]; then
    echo "ERROR: PostgreSQL could not export the backup snapshot." >&2
    exit 1
fi
snapshot_query() {
    docker compose -f "$COMPOSE_FILE" exec -T -e PGPASSWORD db \
        psql -XqAt -v ON_ERROR_STOP=1 -U "$DUMP_USER" -d "$POSTGRES_DB" \
        -c "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SET TRANSACTION SNAPSHOT '$snapshot'; $1"
}
snapshot_query "SELECT DISTINCT COALESCE(facility_id::text, 'system') FROM core_auditlog WHERE entry_hash <> '';" \
    | python3 "${SCRIPT_DIR}/lib/check_anchor_coverage.py" "$HWM_FILE"
MANIFEST_TABLES=(core_facility core_client core_event core_workitem core_auditlog core_attachment)
: > "$MANIFEST_FILE"
for tbl in "${MANIFEST_TABLES[@]}"; do
    MANIFEST_COUNT=$(snapshot_query "SELECT COUNT(*) FROM ${tbl};" | tr -d '[:space:]')
    if [[ ! "$MANIFEST_COUNT" =~ ^[0-9]+$ ]]; then
        echo "ERROR: Zeilenzahl-Manifest ist unvollstaendig (${tbl})."
        exit 1
    fi
    printf 'table_%s=%s\n' "$tbl" "$MANIFEST_COUNT" >> "$MANIFEST_FILE"
done
# The manifest holds row counts and hashes, no personal data; the web service
# reads it through the group for the "last backup" status.
chmod 0640 "$MANIFEST_FILE"

# DB-Backup
echo "Erstelle DB-Backup: ${BACKUP_FILE}"
docker compose -f "$COMPOSE_FILE" exec -T -e PGPASSWORD db \
    pg_dump -U "$DUMP_USER" --snapshot="$snapshot" "$POSTGRES_DB" \
    | gzip \
    | openssl enc -aes-256-cbc -salt -pbkdf2 -pass env:BACKUP_ENCRYPTION_KEY \
    > "$BACKUP_FILE"

exec {snapshot_input}>&-
wait "$snapshot_pid"

if [ ! -s "$BACKUP_FILE" ]; then
    echo "ERROR: DB-Backup-Datei ist leer oder fehlt."
    exit 1
fi

# A4.3: detached HMAC für Integritätsschutz (Encrypt-then-MAC).
backup_write_hmac "$BACKUP_FILE"

echo "DB-Backup erstellt: $(du -h "$BACKUP_FILE" | cut -f1)"

# Medien-Backup (Refs #720)
# tar uses the configured media parent (default /media), so archives keep
# media/... entries without an absolute path and remain compatible with restore.
echo "Erstelle Medien-Backup: ${MEDIA_FILE}"
MEDIA_ROOT_CONTAINER="${MEDIA_ROOT_CONTAINER:-/media/media}"
MEDIA_PARENT="$(dirname "$MEDIA_ROOT_CONTAINER")"
MEDIA_NAME="$(basename "$MEDIA_ROOT_CONTAINER")"
docker compose -f "$COMPOSE_FILE" exec -T web \
    tar -C "$MEDIA_PARENT" -cf - "$MEDIA_NAME" \
    | gzip \
    | openssl enc -aes-256-cbc -salt -pbkdf2 -pass env:BACKUP_ENCRYPTION_KEY \
    > "$MEDIA_FILE"

if [ ! -s "$MEDIA_FILE" ]; then
    echo "ERROR: Medien-Backup-Datei ist leer oder fehlt."
    exit 1
fi

# A4.3: detached HMAC für Integritätsschutz (Encrypt-then-MAC).
backup_write_hmac "$MEDIA_FILE"

echo "Medien-Backup erstellt: $(du -h "$MEDIA_FILE" | cut -f1)"

# Satzbindung: Die signierte Nutzlast nennt den ausgewaehlten Zeitstempel und
# bindet mindestens den verschluesselten Dump, daneben auch Medien und HWM,
# sofern diese Artefakte Teil des Satzes sind.
{
    printf 'backup_timestamp=%s\n' "$TIMESTAMP"
    printf 'db_sha256=%s\n' "$(sha256sum "$BACKUP_FILE" | awk '{print $1}')"
    printf 'media_sha256=%s\n' "$(sha256sum "$MEDIA_FILE" | awk '{print $1}')"
    if [[ -n "$HWM_FILE" ]]; then
        printf 'hwm_sha256=%s\n' "$(sha256sum "$HWM_FILE" | awk '{print $1}')"
    fi
} >> "$MANIFEST_FILE"
backup_write_hmac "$MANIFEST_FILE"

# Nothing is published unless every artefact of the set passes check_file_modes.
# The work directory itself must not be accessible to others either.
WORK_DIR_MODE="$(stat -c '%a' "$WORK_DIR")"
# The last three digits are the permission bits; a leading digit is setgid inherited from the parent.
if (( 8#${WORK_DIR_MODE: -3} & 8#007 )); then
    echo "ERROR: unexpected directory mode ${WORK_DIR_MODE} (no permission for others allowed): ${WORK_DIR}" >&2
    exit 1
fi
mapfile -t SET_ARTIFACTS < <(find "$WORK_DIR" -mindepth 1 -maxdepth 1 -type f | sort)
check_file_modes "backup set" "${SET_ARTIFACTS[@]}"

# Veroeffentlichung: erst die Nutzartefakte, das signierte Manifest zuletzt.
# Es ist der Marker fuer "Satz vollstaendig" — solange es fehlt, gilt der Satz
# als nicht erfolgreich (Refs #2291).
publish_artifact() {
    local source="$1"
    mv -f "$source" "${DAILY_DIR}/${source##*/}" || return 1
    printf '%s/%s\n' "$DAILY_DIR" "${source##*/}"
}
BACKUP_FILE_HMAC="$(publish_artifact "${BACKUP_FILE}.hmac")"
BACKUP_FILE="$(publish_artifact "$BACKUP_FILE")"
MEDIA_FILE_HMAC="$(publish_artifact "${MEDIA_FILE}.hmac")"
MEDIA_FILE="$(publish_artifact "$MEDIA_FILE")"
if [[ -n "$HWM_FILE" ]]; then
    HWM_FILE="$(publish_artifact "$HWM_FILE")"
fi
MANIFEST_FILE_HMAC="$(publish_artifact "${MANIFEST_FILE}.hmac")"
MANIFEST_FILE="$(publish_artifact "$MANIFEST_FILE")"
echo "Zeilenzahl-Manifest mit Satzbindung erstellt: ${MANIFEST_FILE}"

# Weekly-/Monthly-Snapshots werden vor dem Off-Site-Abgleich angelegt, damit
# alle drei Retention-Stufen im selben Lauf uebertragen werden koennen.
# publish_retention_copy <weekly|monthly> <dir>: copies the published set into a
# staging directory below the work directory, checks its modes there, and only
# then moves it into <dir> (manifest last). A rejected copy is never published and
# earlier copies stay untouched; the EXIT trap removes the staging directory.
publish_retention_copy() {
    local kind="$1" dir="$2" stage artifact
    local payload=("$BACKUP_FILE" "$BACKUP_FILE_HMAC" "$MEDIA_FILE" "$MEDIA_FILE_HMAC" ${HWM_FILE:+"$HWM_FILE"})
    local sealed=("$MANIFEST_FILE_HMAC" "$MANIFEST_FILE")
    local staged=()
    stage="${WORK_DIR}/stage-${kind}"
    mkdir "$stage"
    # --preserve=mode keeps the group-readable manifest at 0640 under umask 077.
    cp --preserve=mode "${payload[@]}" "${sealed[@]}" "${stage}/"
    for artifact in "${payload[@]}" "${sealed[@]}"; do
        staged+=("${stage}/${artifact##*/}")
    done
    check_file_modes "${kind} copy" "${staged[@]}"
    for artifact in "${payload[@]}" "${sealed[@]}"; do
        mv -f "${stage}/${artifact##*/}" "${dir}/"
    done
}

DOW=$(date +%u)  # 1=Montag, 7=Sonntag
DOM=$(date +%d)  # Tag des Monats

# Sonntags → Weekly kopieren (DB + Medien + Manifest + HMAC-Sidecars)
if [[ "$DOW" -eq 7 ]]; then
    publish_retention_copy weekly "$WEEKLY_DIR"
    echo "Weekly-Backup kopiert."
fi

# Am 1. des Monats → Monthly kopieren (DB + Medien + Manifest + HMAC-Sidecars)
if [[ "$DOM" -eq "01" ]]; then
    publish_retention_copy monthly "$MONTHLY_DIR"
    echo "Monthly-Backup kopiert."
fi

# Off-Site-Sync (Refs #738; State-File + Sentry: Refs #797).
# BACKUP_OFFSITE_TARGET: rclone-Remote ("rclone:remote:bucket"),
# S3-URL ("s3://bucket/path") oder SCP-Target ("user@host:/path").
#
# Failure-Mode: jeder Fehler erhoeht einen persistenten Counter im
# State-File ``$BACKUP_STATE_DIR/.offsite_state``. Erst beim ZWEITEN
# aufeinanderfolgenden Fehler beendet das Skript mit Exit-Code 1 — das
# fuehrt zu einer sichtbaren Cron-Warnung. Einzelne transiente
# Fehler werden weiterhin nur geloggt, das lokale Backup ist gerettet
# und Off-Site darf beim naechsten Run nachziehen.
OFFSITE_OK=true
if [[ -n "${BACKUP_OFFSITE_TARGET:-}" ]]; then
    echo "Synce Daily-, Weekly- und Monthly-Backups nach: ${BACKUP_OFFSITE_TARGET}"
    case "$BACKUP_OFFSITE_TARGET" in
        rclone:*)
            REMOTE="${BACKUP_OFFSITE_TARGET#rclone:}"
            rclone copy "$DAILY_DIR" "$REMOTE/daily" \
                --include "*.enc" --include "*.hmac" --include "*.manifest" --include "audit_hwm-*.json" --transfers 2 \
                || { echo "ERROR: rclone copy fehlgeschlagen — Off-Site nicht aktualisiert."; OFFSITE_OK=false; }
            rclone copy "$WEEKLY_DIR" "$REMOTE/weekly" \
                --include "*.enc" --include "*.hmac" --include "*.manifest" --include "audit_hwm-*.json" --transfers 2 \
                || { echo "ERROR: rclone copy fehlgeschlagen — Weekly-Off-Site nicht aktualisiert."; OFFSITE_OK=false; }
            rclone copy "$MONTHLY_DIR" "$REMOTE/monthly" \
                --include "*.enc" --include "*.hmac" --include "*.manifest" --include "audit_hwm-*.json" --transfers 2 \
                || { echo "ERROR: rclone copy fehlgeschlagen — Monthly-Off-Site nicht aktualisiert."; OFFSITE_OK=false; }
            ;;
        s3://*)
            command -v aws >/dev/null 2>&1 || {
                echo "ERROR: aws-CLI nicht installiert — Off-Site (S3) nicht moeglich."; OFFSITE_OK=false; }
            if [[ "$OFFSITE_OK" == true ]]; then
                aws s3 sync "$DAILY_DIR" "${BACKUP_OFFSITE_TARGET}/daily" \
                    --exclude "*" --include "*.enc" --include "*.hmac" --include "*.manifest" --include "audit_hwm-*.json" \
                    || { echo "ERROR: aws s3 sync fehlgeschlagen — Off-Site nicht aktualisiert."; OFFSITE_OK=false; }
                aws s3 sync "$WEEKLY_DIR" "${BACKUP_OFFSITE_TARGET}/weekly" \
                    --exclude "*" --include "*.enc" --include "*.hmac" --include "*.manifest" --include "audit_hwm-*.json" \
                    || { echo "ERROR: aws s3 sync fehlgeschlagen — Weekly-Off-Site nicht aktualisiert."; OFFSITE_OK=false; }
                aws s3 sync "$MONTHLY_DIR" "${BACKUP_OFFSITE_TARGET}/monthly" \
                    --exclude "*" --include "*.enc" --include "*.hmac" --include "*.manifest" --include "audit_hwm-*.json" \
                    || { echo "ERROR: aws s3 sync fehlgeschlagen — Monthly-Off-Site nicht aktualisiert."; OFFSITE_OK=false; }
            fi
            ;;
        *@*:*)
            # SCP gleicht ebenfalls alle Retention-Stufen ab, sodass ein nach
            # einem transienten Fehler ausgelassener Satz nachgeholt wird.
            scp -q -B -r "$DAILY_DIR" "$WEEKLY_DIR" "$MONTHLY_DIR" \
                "${BACKUP_OFFSITE_TARGET%/}/" \
                || { echo "ERROR: scp fehlgeschlagen — Off-Site nicht aktualisiert."; OFFSITE_OK=false; }
            ;;
        *)
            echo "ERROR: BACKUP_OFFSITE_TARGET-Format nicht erkannt: ${BACKUP_OFFSITE_TARGET}"
            echo "  Erwartet: rclone:<remote:path>, s3://<bucket/path> oder <user@host:/path>"
            OFFSITE_OK=false
            ;;
    esac

    # State-File: Counter aufeinanderfolgender Fehler. Default-Pfad liegt
    # neben den Host-Backups (BACKUP_HOST_DIR), kann aber per BACKUP_STATE_DIR
    # ueberschrieben werden (z.B. /var/lib/anlaufstelle).
    OFFSITE_STATE_FILE="${BACKUP_STATE_DIR:-$BACKUP_HOST_DIR}/.offsite_state"
    mkdir -p "$(dirname "$OFFSITE_STATE_FILE")"
    PREV_FAIL_COUNT=0
    if [[ -f "$OFFSITE_STATE_FILE" ]]; then
        PREV_FAIL_COUNT=$(cat "$OFFSITE_STATE_FILE" 2>/dev/null || echo 0)
    fi

    if [[ "$OFFSITE_OK" == true ]]; then
        echo "Off-Site-Sync erfolgreich."
        echo 0 > "$OFFSITE_STATE_FILE"
    else
        FAIL_COUNT=$((PREV_FAIL_COUNT + 1))
        echo "$FAIL_COUNT" > "$OFFSITE_STATE_FILE"
        echo "ERROR: Off-Site-Fehler #${FAIL_COUNT} — State persisted: ${OFFSITE_STATE_FILE}"
        # Sentry-Hook (optional) — wenn ein Hook-Skript hinterlegt ist und
        # SENTRY_DSN gesetzt ist, leiten wir den Fehler an den Operator weiter.
        # Kein hartes Bash-Sentry-SDK notwendig — der Operator kann z.B.
        # ``sentry-cli send-event`` oder ein eigenes curl-Skript einhaengen.
        if [[ -n "${SENTRY_DSN:-}" && -n "${BACKUP_SENTRY_HOOK:-}" && -x "${BACKUP_SENTRY_HOOK}" ]]; then
            "$BACKUP_SENTRY_HOOK" "Off-Site-Backup fehlgeschlagen (#${FAIL_COUNT})" \
                "${BACKUP_OFFSITE_TARGET}" || true
        fi
        if (( FAIL_COUNT >= 2 )); then
            echo "FATAL: Off-Site-Sync seit ${FAIL_COUNT} aufeinanderfolgenden Laeufen kaputt — Skript bricht ab."
            exit 1
        fi
    fi
fi

# Rotation erst nach einem erfolgreichen Off-Site-Abgleich. Schon der erste
# Sync-Fehler setzt die lokale Loeschung aus, auch wenn er fuer die bestehende
# Zwei-Fehler-Alarmierung noch keinen harten Exit ausloest.
if [[ "$OFFSITE_OK" == false ]]; then
    echo "WARNUNG: Rotation ausgesetzt — Off-Site-Sync war nicht vollstaendig."
else
    find "$DAILY_DIR" \( -name "*.sql.gz.enc" -o -name "*.sql.gz.enc.hmac" \) -mtime +7 -delete
    find "$DAILY_DIR" \( -name "*_media.tar.gz.enc" -o -name "*_media.tar.gz.enc.hmac" \) -mtime +7 -delete
    find "$DAILY_DIR" \( -name "*.manifest" -o -name "*.manifest.hmac" \) -mtime +7 -delete
    find "$WEEKLY_DIR" \( -name "*.sql.gz.enc" -o -name "*.sql.gz.enc.hmac" \) -mtime +28 -delete
    find "$WEEKLY_DIR" \( -name "*_media.tar.gz.enc" -o -name "*_media.tar.gz.enc.hmac" \) -mtime +28 -delete
    find "$WEEKLY_DIR" \( -name "*.manifest" -o -name "*.manifest.hmac" \) -mtime +28 -delete
    find "$MONTHLY_DIR" \( -name "*.sql.gz.enc" -o -name "*.sql.gz.enc.hmac" \) -mtime +90 -delete
    find "$MONTHLY_DIR" \( -name "*_media.tar.gz.enc" -o -name "*_media.tar.gz.enc.hmac" \) -mtime +90 -delete
    find "$MONTHLY_DIR" \( -name "*.manifest" -o -name "*.manifest.hmac" \) -mtime +90 -delete
    find "$DAILY_DIR" -name "audit_hwm-*.json" -mtime +7 -delete
    find "$WEEKLY_DIR" -name "audit_hwm-*.json" -mtime +28 -delete
    find "$MONTHLY_DIR" -name "audit_hwm-*.json" -mtime +90 -delete
    echo "Rotation abgeschlossen."
fi
