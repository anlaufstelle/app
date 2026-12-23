#!/usr/bin/env bash
set -euo pipefail

# Anlaufstelle Restore-Skript
# Stellt verschlüsselte DB- und Medien-Backups wieder her.
#
# Verwendung:
#   $0 [options] <db-backup.sql.gz.enc>                       # DB only
#   $0 [options] <db-backup.sql.gz.enc> <media.tar.gz.enc>    # DB + media (Refs #720)
# Options: --yes, --skip-audit-anchor, --accept-missing-media, --help
#
# --yes (or RESTORE_CONFIRM=ja) confirms the destructive restore without a
# prompt.
# --skip-audit-anchor explicitly bypasses the Compose anchor default on a
# host without a custom DJANGO_AUDIT_HWM_PATH. The anchor is neither checked
# nor restored, so this override does not prove an anchored audit chain.
# --accept-missing-media explicitly restores a database with attachments although
# the media archive of the set is lost (Refs #3342). The media volume stays as it
# is. The option covers only the absence of the archive: one that is passed is
# checked in full, and such a restore does not prove that media can be restored.
# Media restore stages data next to /media/media, checks every attachment,
# then activates it. Archives contain media/... relative to the media parent.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# SCRIPT_DIR ist <repo>/scripts/ops — der Repo-Root (mit docker-compose.prod.yml)
# liegt ZWEI Ebenen darueber. Ein einfaches ``dirname "$SCRIPT_DIR"`` zeigte
# faelschlich auf <repo>/scripts, sodass COMPOSE_FILE ins Leere lief (Refs #1336).
PROJECT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
COMPOSE_FILE="${PROJECT_DIR}/docker-compose.prod.yml"

# Fruehzeitiger, klarer Abbruch statt kryptischem docker-Fehler (Refs #1336).
if [[ ! -f "$COMPOSE_FILE" ]]; then
    echo "FEHLER: Compose-Datei nicht gefunden: ${COMPOSE_FILE}" >&2
    echo "  Erwartet im Repo-Root — liegt restore.sh unter <repo>/scripts/ops/?" >&2
    exit 1
fi

# Full Compose file list: the base file, then compose.legal.yml and
# compose.override.yml if they sit next to it. As soon as one -f is given,
# Compose stops loading compose.override.yml on its own, so every call below
# goes through this array.
COMPOSE=(docker compose -f "$COMPOSE_FILE")
for compose_extra_file in "${PROJECT_DIR}/compose.legal.yml" "${PROJECT_DIR}/compose.override.yml"; do
    if [[ -f "$compose_extra_file" ]]; then
        COMPOSE+=(-f "$compose_extra_file")
    fi
done

# A4.3: Encrypt-then-MAC-Helfer (backup_verify_hmac).
# shellcheck source=scripts/ops/_backup_common.sh
source "${SCRIPT_DIR}/_backup_common.sh"
# shellcheck source=scripts/ops/lib/quick_exit_revision.sh
source "${SCRIPT_DIR}/lib/quick_exit_revision.sh"
# Satz-/Manifestpruefung, geteilt mit ``backup.sh --verify`` (Refs #2290, #2292).
# shellcheck source=scripts/ops/lib/backup-set.sh
source "${SCRIPT_DIR}/lib/backup-set.sh"
# Reads dotenv files as data, never as shell code.
# shellcheck source=scripts/ops/lib/env-file.sh
source "${SCRIPT_DIR}/lib/env-file.sh"

# Bestaetigung (Refs #2318): Ein per Pipe zugefuehrtes "ja" wurde frueher von
# einem vorgelagerten ``docker compose exec -T``-Aufruf verbraucht; die Kette
# brach danach ab — nachdem die Ziel-Datenbank bereits geleert war. Deshalb
# gibt es jetzt einen expliziten Schalter (``--yes`` bzw. ``RESTORE_CONFIRM=ja``),
# alle Vorpruefungen lesen nichts mehr von stdin, und JEDER zerstoerende Schritt
# liegt hinter der Bestaetigung.
ASSUME_YES=0
SKIP_AUDIT_ANCHOR=0
ACCEPT_MISSING_MEDIA=0
usage() {
    echo "Usage: $0 [--yes] [--skip-audit-anchor] [--accept-missing-media] <db-backup.sql.gz.enc> [media-backup.tar.gz.enc]"
    echo "  --yes                   confirm without prompting (alternatively RESTORE_CONFIRM=ja)"
    echo "  --skip-audit-anchor     restore a set with a bound audit anchor although DJANGO_AUDIT_HWM_PATH"
    echo "                          is not set; the anchor is then neither checked nor restored"
    echo "  --accept-missing-media  restore a database with attachments although the media archive of the"
    echo "                          set is lost; the media volume stays as it is"
    echo "  --help                  show this help"
}
POSITIONAL=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --yes) ASSUME_YES=1; shift ;;
        --skip-audit-anchor) SKIP_AUDIT_ANCHOR=1; shift ;;
        --accept-missing-media) ACCEPT_MISSING_MEDIA=1; shift ;;
        --help) usage; exit 0 ;;
        --) shift; POSITIONAL+=("$@"); break ;;
        --*) echo "ERROR: unknown option: $1 (allowed: --yes, --skip-audit-anchor, --accept-missing-media, --help)" >&2; exit 1 ;;
        *) POSITIONAL+=("$1"); shift ;;
    esac
done
if [[ ${#POSITIONAL[@]} -lt 1 || ${#POSITIONAL[@]} -gt 2 ]]; then
    usage
    exit 1
fi

BACKUP_FILE="${POSITIONAL[0]}"
MEDIA_FILE="${POSITIONAL[1]:-}"

if [[ ! -f "$BACKUP_FILE" ]]; then
    echo "Fehler: DB-Backup-Datei nicht gefunden: $BACKUP_FILE"
    exit 1
fi

# .env laden falls vorhanden
if [[ -f "${PROJECT_DIR}/.env" ]]; then
    load_env_file "${PROJECT_DIR}/.env"
fi

# An explicit legacy recovery override remains available on an unconfigured host.
if [[ "$SKIP_AUDIT_ANCHOR" != "1" ]]; then
    DJANGO_AUDIT_HWM_PATH="${DJANGO_AUDIT_HWM_PATH:-/data/audit_hwm.json}"
fi

: "${POSTGRES_USER:?POSTGRES_USER nicht gesetzt}"
: "${POSTGRES_DB:?POSTGRES_DB nicht gesetzt}"
: "${BACKUP_ENCRYPTION_KEY:?BACKUP_ENCRYPTION_KEY nicht gesetzt}"
if [[ ! "$POSTGRES_DB" =~ ^[A-Za-z0-9_-]+$ ]]; then
    echo "FEHLER: POSTGRES_DB darf nur Buchstaben, Ziffern, Unterstriche und Bindestriche enthalten." >&2
    exit 1
fi
if [[ -n "${POSTGRES_ADMIN_USER:-}" && ! "$POSTGRES_ADMIN_USER" =~ ^[A-Za-z0-9_-]+$ ]]; then
    echo "FEHLER: POSTGRES_ADMIN_USER darf nur Buchstaben, Ziffern, Unterstriche und Bindestriche enthalten." >&2
    exit 1
fi
MEDIA_ROOT_CONTAINER="${MEDIA_ROOT_CONTAINER:-/media/media}"
backup_require_real_key

# Der Backup-Satz wird als Ganzes authentifiziert: signiertes Manifest,
# Satzkennung, Dump-Hash und — sofern im Manifest gebunden — Medien-Archiv samt
# Sidecar und Hash. Dieselbe Pruefung fuehrt ``backup.sh --verify`` aus, damit
# Verify und Restore nicht auseinanderlaufen (Refs #2290, #2292).
MANIFEST_FILE="$(backup_set_manifest_path "$BACKUP_FILE")"
if [[ ! -f "$MANIFEST_FILE" ]]; then
    echo "ERROR: the mandatory manifest of the backup set is missing: ${MANIFEST_FILE}" >&2
    echo "  Without the signed manifest there is no set binding (timestamp, dump and media hashes)" >&2
    echo "  and no row-count comparison, so the set is not restored. Fetch the complete set:" >&2
    echo "  dump, media archive and manifest, each with its .hmac sidecar." >&2
    exit 1
fi
echo "Prüfe Integrität und Bindung des Backup-Satzes (Manifest, HMAC)..."
backup_set_load "$MANIFEST_FILE"
if [[ "$ACCEPT_MISSING_MEDIA" -eq 1 && -n "$MEDIA_FILE" ]]; then
    echo "HINWEIS: --accept-missing-media hat hier keine Wirkung: Das übergebene Medienarchiv wird vollständig geprüft." >&2
    ACCEPT_MISSING_MEDIA=0
fi
# backup.sh always binds a media archive, so a lost one already fails here. Only
# the accepted absence lifts that binding; dump, set ID and anchor stay bound.
BOUND_MEDIA_FILE=""
# An archive next to the dump that the manifest does not bind cannot be restored:
# nothing proves that it belongs to this set. It is only named to the operator.
UNBOUND_MEDIA_FILE=""
if [[ -n "$BACKUP_SET_MEDIA_SHA256" ]]; then
    BOUND_MEDIA_FILE="$(backup_set_media_path "$BACKUP_FILE")"
elif [[ -e "$(backup_set_media_path "$BACKUP_FILE")" ]]; then
    UNBOUND_MEDIA_FILE="$(backup_set_media_path "$BACKUP_FILE")"
fi
if [[ "$ACCEPT_MISSING_MEDIA" -eq 1 ]]; then
    if [[ -n "$BOUND_MEDIA_FILE" && -e "$BOUND_MEDIA_FILE" ]]; then
        echo "ERROR: the media archive of this set is not missing; pass it as the second argument: ${BOUND_MEDIA_FILE}" >&2
        exit 1
    fi
    BACKUP_SET_MEDIA_SHA256=""
fi
if ! backup_set_verify_artifacts "$BACKUP_FILE" "$MEDIA_FILE"; then
    # Explain the way out only if the missing archive is the sole reason.
    if [[ -n "$BOUND_MEDIA_FILE" && ! -f "$MEDIA_FILE" ]] \
        && BACKUP_SET_MEDIA_SHA256="" backup_set_verify_artifacts "$BACKUP_FILE" 2>/dev/null; then
        if [[ -e "$BOUND_MEDIA_FILE" ]]; then
            echo "  The archive is not missing; pass it as the second argument: ${BOUND_MEDIA_FILE}" >&2
        else
            echo "  Look for the archive first, also at the off-site destination: ${BOUND_MEDIA_FILE##*/}" >&2
            echo "  Only if it is lost for good and the media volume still exists, repeat without a second argument" >&2
            echo "  and with --accept-missing-media (docs/disaster-recovery.md § 6, Medienarchiv verloren). Nothing was changed." >&2
        fi
    fi
    exit 1
fi

if [[ -n "$MEDIA_FILE" && ! -f "$MEDIA_FILE" ]]; then
    echo "Fehler: Medien-Backup-Datei nicht gefunden: $MEDIA_FILE"
    exit 1
fi

# Wenn ein Audit-HWM konfiguriert ist, gehoert ausschliesslich die Datei mit
# demselben Zeitstempel wie der DB-Dump zum Restore-Satz. Fehlt sie, darf der
# Zielhost nicht still ohne externen Anker weiterlaufen.
BACKUP_TIMESTAMP="${BACKUP_FILE##*/}"
BACKUP_TIMESTAMP="${BACKUP_TIMESTAMP#anlaufstelle_}"
BACKUP_TIMESTAMP="${BACKUP_TIMESTAMP%.sql.gz.enc}"
HWM_FILE=""
# A set that binds an audit anchor is only restored without it on explicit request:
# otherwise the restored audit chain would silently lose its external anchor.
if [[ -z "${DJANGO_AUDIT_HWM_PATH:-}" && -n "$BACKUP_SET_HWM_SHA256" ]]; then
    if [[ "$SKIP_AUDIT_ANCHOR" -ne 1 ]]; then
        echo "FEHLER: Der Satz enthält einen Audit-Anker, dieser Host hat aber keinen Ankerpfad konfiguriert." >&2
        echo "  DJANGO_AUDIT_HWM_PATH in .env setzen (Vorgabe: /data/audit_hwm.json) und den Restore wiederholen." >&2
        echo "  Nur wer bewusst ohne Anker wiederherstellen will, startet erneut mit --skip-audit-anchor." >&2
        echo "  Es wurde nichts verändert." >&2
        exit 1
    fi
    echo "WARNUNG: --skip-audit-anchor gesetzt: Der Satz enthält einen Audit-Anker, dieser Host hat keinen Ankerpfad." >&2
    echo "  Die Vorpruefung lief ohne Audit-Anker; der gebundene Anker wurde nicht geprueft." >&2
    echo "  DJANGO_AUDIT_HWM_PATH ist nicht gesetzt — der Anker wird NICHT eingespielt; die Audit-Kette gilt" >&2
    echo "  nach dem Restore als unverankert (docs/disaster-recovery.md § 6 Schritt 4b)." >&2
fi
if [[ -n "${DJANGO_AUDIT_HWM_PATH:-}" ]]; then
    if [[ "${BACKUP_FILE##*/}" != "anlaufstelle_${BACKUP_TIMESTAMP}.sql.gz.enc" ]]; then
        echo "FEHLER: DB-Backup-Dateiname enthaelt keinen auswertbaren Zeitstempel fuer den Audit-HWM." >&2
        exit 1
    fi
    HWM_FILE="${BACKUP_FILE%/*}/audit_hwm-${BACKUP_TIMESTAMP}.json"
    if [[ "$BACKUP_FILE" != */* ]]; then
        HWM_FILE="./audit_hwm-${BACKUP_TIMESTAMP}.json"
    fi
    if [[ ! -f "$HWM_FILE" ]]; then
        echo "FEHLER: Zum DB-Backup gehoerender Audit-HWM fehlt: ${HWM_FILE}" >&2
        exit 1
    fi
    if [[ ! -s "$HWM_FILE" ]]; then
        echo "FEHLER: Zum DB-Backup gehoerender Audit-HWM ist leer: ${HWM_FILE}" >&2
        exit 1
    fi
    # Der Anker ist Teil des signierten Satzes (Refs #2290).
    backup_set_verify_artifacts "$BACKUP_FILE" "$MEDIA_FILE" "$HWM_FILE"
fi

# Der Plain-SQL-Dump enthaelt OWNER-TO-/FORCE-RLS-Statements und COPY in
# FORCE-RLS-Tabellen — das scheitert unter der App-Rolle (NOBYPASSRLS, kein
# DDL-Owner-Recht). Bootstrap-Superuser via Local-Socket-Trust im
# db-Container — wie scripts/ops/restore-drill.sh (Review N4).
SU_USER="${POSTGRES_SUPERUSER:-postgres}"

# Wiederherstellungsweg (Refs #2290): Der Plain-SQL-Dump enthaelt keine
# Bereinigungsanweisungen. In eine bereits migrierte Zielinstallation
# eingespielt, kollidieren seine CREATE-Anweisungen mit den vorhandenen
# Objekten; der Import bricht ab. Deshalb wird IMMER zuerst eine frische
# Wiederherstellungs-Datenbank gefuellt und gegen das Manifest verifiziert —
# erst danach wird unter Schreibruhe umgeschaltet (Rename). Der bisherige
# Bestand bleibt als eigene Datenbank erhalten und wird nicht geloescht.
SWITCH_STAMP="$(date +%Y%m%d%H%M%S)"
RESTORE_DB="${POSTGRES_DB}_restore_$$"
OLD_DB="${POSTGRES_DB}_vor_restore_${SWITCH_STAMP}_$$"
for candidate in "$RESTORE_DB" "$OLD_DB"; do
    if [[ ${#candidate} -gt 63 ]]; then
        echo "FEHLER: Abgeleiteter Datenbankname ist laenger als 63 Zeichen: ${candidate}" >&2
        echo "  POSTGRES_DB kuerzen — PostgreSQL schneidet laengere Namen ab." >&2
        exit 1
    fi
done

# Alle Steuerabfragen laufen ohne stdin, damit sie keine durchgereichte
# Bestaetigung aufbrauchen (Refs #2318).
db_psql() {
    "${COMPOSE[@]}" exec -T db \
        psql -v ON_ERROR_STOP=1 -U "$SU_USER" "$@" < /dev/null
}

# Refs #3098: devices keep the quick-exit revisions they received, also those
# issued after the backup. Read the last one of the replaced database (writers
# are stopped) and restart the restored sequence above it, so the first online
# page replaces an older stored state. A backup taken before the revision
# migration has no sequence; the migration creates it later. Zero stands only for
# a replaced database without revisions: a failed or unreadable query stops the
# restore before the switch.
advance_quick_exit_revisions() {
    local issued=0 present
    if [[ "$TARGET_EXISTS" == "1" ]]; then
        issued=$(db_psql -d "$POSTGRES_DB" -t -A -c "SELECT COALESCE(MAX(last_value), 0) FROM pg_sequences WHERE sequencename = '${QUICK_EXIT_SEQUENCE}';") \
            || return 1
        issued=${issued//[[:space:]]/}
        [[ "$issued" =~ ^[0-9]+$ ]] || return 1
    fi
    present=$(db_psql -d "$RESTORE_DB" -t -A -c "SELECT to_regclass('${QUICK_EXIT_SEQUENCE}') IS NOT NULL;") || return 1
    present=${present//[[:space:]]/}
    case "$present" in
        t) ;;
        f) return 0 ;;
        *) return 1 ;;
    esac
    db_psql -d "$RESTORE_DB" -c "$(quick_exit_advance_sql "$issued")" > /dev/null
}

# One-shot maintenance containers also work when a previous restore stopped web.
media_exec() {
    "${COMPOSE[@]}" run --rm --entrypoint "$1" -T maintenance "${@:2}" < /dev/null
}

validate_or_install_hwm() {
    local mode="$1"
    local expected_size expected_sha256
    expected_size=$(wc -c < "$HWM_FILE" | tr -d '[:space:]')
    expected_sha256=$(sha256sum "$HWM_FILE" | awk '{print $1}')
    HWM_EXPECTED_SIZE="$expected_size"
    HWM_EXPECTED_SHA256="$expected_sha256"
    "${COMPOSE[@]}" run --rm --entrypoint sh -T maintenance \
        -c '
            set -eu
            mode="$1"; target="$2"; expected_size="$3"; expected_sha256="$4"
            HWM_CHECK="/tmp/hwm-check.$$"
            trap '\''rm -f "$HWM_CHECK" "${HWM_TEMP:-}"'\'' EXIT HUP INT TERM
            umask 077
            cat > "$HWM_CHECK"
            DJANGO_AUDIT_HWM_PATH="$HWM_CHECK" python manage.py shell -c '\''from core.services.audit.hwm import HighWaterMarkStore; import os; HighWaterMarkStore.load(os.environ["DJANGO_AUDIT_HWM_PATH"])'\''
            python -c '\''import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
chains = data.get("chains")
def valid_chain(value):
    if not isinstance(value, dict):
        return False
    if "retired" in value:
        return (isinstance(value["retired"], str) and bool(value["retired"])
                and isinstance(value.get("reason"), str) and bool(value["reason"])
                and ("count" not in value or type(value["count"]) is int)
                and "last_entry_hash" not in value)
    return type(value.get("count")) is int and isinstance(value.get("last_entry_hash"), str)
if data.get("version") != 1 or not isinstance(chains, dict) or not all(valid_chain(value) for value in chains.values()):
    raise SystemExit("Audit-HWM: Pflichtfelder oder Feldtypen ungueltig")'\'' "$HWM_CHECK"
            if test "$mode" = validate; then
                exit 0
            fi
            target_dir=$(dirname "$target")
            HWM_TEMP="${target_dir}/.audit-hwm-restore.$$"
            cat "$HWM_CHECK" > "$HWM_TEMP"
            actual_size=$(wc -c < "$HWM_TEMP" | tr -d "[:space:]")
            actual_sha256=$(sha256sum "$HWM_TEMP" | cut -d " " -f 1)
            test "$actual_size" = "$expected_size"
            test "$actual_sha256" = "$expected_sha256"
            mv -f "$HWM_TEMP" "$target"
        ' sh "$mode" "$DJANGO_AUDIT_HWM_PATH" "$HWM_EXPECTED_SIZE" "$HWM_EXPECTED_SHA256" < "$HWM_FILE"
}

# Beide Artefakte authentifizieren, bevor die Bestaetigung abgefragt und die
# Datenbank als erste destruktive Aktion eingespielt wird (Refs #2195).
echo "Prüfe Integrität des DB-Backups (HMAC)..."
backup_verify_hmac "$BACKUP_FILE"
if [[ -n "$MEDIA_FILE" ]]; then
    echo "Prüfe Integrität des Medien-Backups (HMAC)..."
    backup_verify_hmac "$MEDIA_FILE"
fi
if [[ -n "$HWM_FILE" ]]; then
    echo "Validiere Audit-HWM vor der Wiederherstellung ..."
    validate_or_install_hwm validate
fi
if [[ -n "$MEDIA_FILE" ]]; then
    MEDIA_ROOT_EFFECTIVE=""
    # A sentinel after the value keeps the command substitution from stripping
    # trailing newlines, which would let a differing path pass as equal.
    # ``< /dev/null``: die Vorpruefung darf eine per Pipe zugefuehrte Bestaetigung
    # nicht aufbrauchen (Refs #2318).
    if ! MEDIA_ROOT_EFFECTIVE=$(timeout 30s "${COMPOSE[@]}" run --rm --entrypoint sh -T maintenance \
        -c 'printf "%s@" "$MEDIA_ROOT"' < /dev/null) || [[ "$MEDIA_ROOT_EFFECTIVE" != *@ ]]; then
        echo "ERROR: MEDIA_ROOT of the maintenance container could not be determined." >&2
        echo "  MEDIA_ROOT='<nicht ermittelbar>', MEDIA_ROOT_CONTAINER='${MEDIA_ROOT_CONTAINER}'." >&2
        echo "  Werte in ${PROJECT_DIR}/.env pruefen und angleichen." >&2
        exit 1
    fi
    MEDIA_ROOT_EFFECTIVE="${MEDIA_ROOT_EFFECTIVE%@}"
    if [[ -z "$MEDIA_ROOT_EFFECTIVE" ]]; then
        echo "ERROR: MEDIA_ROOT of the maintenance container is empty." >&2
        echo "  MEDIA_ROOT='<leer>', MEDIA_ROOT_CONTAINER='${MEDIA_ROOT_CONTAINER}'." >&2
        echo "  Werte in ${PROJECT_DIR}/.env pruefen und angleichen." >&2
        exit 1
    fi
    if [[ "$MEDIA_ROOT_EFFECTIVE" != "$MEDIA_ROOT_CONTAINER" ]]; then
        echo "FEHLER: Medienpfade weichen voneinander ab." >&2
        echo "  MEDIA_ROOT='${MEDIA_ROOT_EFFECTIVE}', MEDIA_ROOT_CONTAINER='${MEDIA_ROOT_CONTAINER}'." >&2
        echo "  Werte in ${PROJECT_DIR}/.env pruefen und angleichen." >&2
        exit 1
    fi
fi

echo "WARNUNG: Die Datenbank '${POSTGRES_DB}' wird auf den Backup-Stand umgeschaltet!"
echo "Wiederherstellungs-DB: ${RESTORE_DB} (wird gefuellt und verifiziert)"
echo "Bisheriger Stand bleibt als: ${OLD_DB}"
echo "Schreibruhe: web- und cron-Container werden vor der Umschaltung gestoppt."
echo "DB-Backup:    ${BACKUP_FILE}"
if [[ -n "$HWM_FILE" ]]; then
    echo "Audit-HWM:    ${HWM_FILE}"
fi
if [[ -n "$MEDIA_FILE" ]]; then
    echo "WARNUNG: Der MEDIA_ROOT-Inhalt wird ueberschrieben!"
    echo "Medien-Backup: ${MEDIA_FILE}"
elif [[ "$ACCEPT_MISSING_MEDIA" -eq 1 ]]; then
    echo "WARNUNG: --accept-missing-media gesetzt: Medien werden NICHT wiederhergestellt, das Medien-Volume bleibt unverändert."
fi
if [[ -n "$UNBOUND_MEDIA_FILE" ]]; then
    echo "WARNUNG: Neben dem Dump liegt ein Medienarchiv. Es ist vorhanden, aber im Manifest nicht gebunden: ${UNBOUND_MEDIA_FILE##*/}"
    echo "  Es ist nicht belegt, dass es zu diesem Satz gehört; es wird nicht wiederhergestellt."
fi
RESTORE_CONFIRMED=0
if [[ "$ASSUME_YES" -eq 1 || "${RESTORE_CONFIRM:-}" == "ja" ]]; then
    echo "Bestaetigung liegt vor (--yes bzw. RESTORE_CONFIRM=ja)."
    RESTORE_CONFIRMED=1
elif read -r -t "${RESTORE_CONFIRM_TIMEOUT:-300}" -p "Fortfahren? (ja/nein): " CONFIRM \
    && [[ "$CONFIRM" == "ja" ]]; then
    RESTORE_CONFIRMED=1
fi

if [[ "$RESTORE_CONFIRMED" -ne 1 ]]; then
    echo "Abgebrochen — ohne Bestaetigung wird nichts veraendert." >&2
    echo "  Nicht-interaktiv: --yes uebergeben oder RESTORE_CONFIRM=ja setzen." >&2
    exit 1
fi

# --- Ab hier beginnen die zerstoerenden Schritte (Refs #2318) --------------

RESTORE_DB_CREATED=0
SWITCHED=0
SWITCH_PENDING=0
OLD_DB_KEPT=0
MEDIA_STAGED=0
RESTORE_PHASE="preparation"
RESTORE_COMPLETE=0
REPEAT_COMMAND="restore.sh --yes"
if [[ "$SKIP_AUDIT_ANCHOR" -eq 1 ]]; then
    REPEAT_COMMAND+=" --skip-audit-anchor"
fi
if [[ "$ACCEPT_MISSING_MEDIA" -eq 1 ]]; then
    REPEAT_COMMAND+=" --accept-missing-media"
fi
cleanup_restore_db() {
    if [[ "$SWITCHED" -eq 1 ]]; then
        if [[ "$RESTORE_COMPLETE" -ne 1 ]]; then
            echo "ERROR: restore incomplete; writers must remain stopped. phase=${RESTORE_PHASE}" >&2
            echo "  database=${POSTGRES_DB}; previous_database=${OLD_DB}" >&2
            echo "  media=${MEDIA_ROOT_CONTAINER}; staging=${MEDIA_STAGE:-none}; previous_media=${MEDIA_OLD:-none}" >&2
            echo "  anchor=${DJANGO_AUDIT_HWM_PATH:-none}; signed_set=${BACKUP_FILE}" >&2
            echo "  Repeat ${REPEAT_COMMAND} with the same signed DB/media archives after fixing the error; do not start web or cron." >&2
        fi
        return
    fi
    if [[ "$MEDIA_STAGED" -eq 1 ]]; then
        media_exec rm -rf "$MEDIA_STAGE" > /dev/null 2>&1 || true
    fi
    if [[ "$SWITCH_PENDING" -eq 1 ]]; then
        # Abbruch (auch per Signal) zwischen den beiden Umbenennungen: der
        # verifizierte Stand ist das Wertvollste im Spiel und wird NICHT
        # verworfen. Stattdessen den bisherigen Stand zurueckholen.
        echo "ABBRUCH waehrend der Umschaltung — der verifizierte Stand bleibt als '${RESTORE_DB}' erhalten." >&2
        if [[ "$OLD_DB_KEPT" -eq 1 ]]; then
            if db_psql -d postgres -c "ALTER DATABASE \"${OLD_DB}\" RENAME TO \"${POSTGRES_DB}\";" > /dev/null 2>&1; then
                echo "Bisheriger Stand wurde unter '${POSTGRES_DB}' zurueckgeholt." >&2
            else
                echo "Rueckholen nicht moeglich (evtl. war die Sicherung noch nicht aktiv) — von Hand pruefen:" >&2
                echo "  ALTER DATABASE \"${OLD_DB}\" RENAME TO \"${POSTGRES_DB}\";" >&2
            fi
        fi
        echo "Alternativ den verifizierten Stand aktivieren:" >&2
        echo "  ALTER DATABASE \"${RESTORE_DB}\" RENAME TO \"${POSTGRES_DB}\";" >&2
        return
    fi
    if [[ "$RESTORE_DB_CREATED" -eq 1 ]]; then
        echo "Raeume Wiederherstellungs-Datenbank '${RESTORE_DB}' auf..." >&2
        db_psql -d postgres -c "DROP DATABASE IF EXISTS \"${RESTORE_DB}\";" > /dev/null 2>&1 || true
    fi
}
trap cleanup_restore_db EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "Lege Wiederherstellungs-Datenbank '${RESTORE_DB}' an..."
db_psql -d postgres -c "DROP DATABASE IF EXISTS \"${RESTORE_DB}\";" > /dev/null
RESTORE_DB_CREATED=1
if [[ -n "${POSTGRES_ADMIN_USER:-}" ]]; then
    db_psql -d postgres -c "CREATE DATABASE \"${RESTORE_DB}\" OWNER \"${POSTGRES_ADMIN_USER}\";" > /dev/null
else
    db_psql -d postgres -c "CREATE DATABASE \"${RESTORE_DB}\";" > /dev/null
fi

# DB-Import in die Wiederherstellungs-DB — beide HMAC-Sidecars wurden in der
# Vorpruefung verifiziert. Direkt vor der Nutzung erneut pruefen, damit die
# interaktive Wartezeit das Pruef-Nutzungs-Fenster nicht vergroessert (Refs #2195).
echo "Stelle DB-Backup in '${RESTORE_DB}' wieder her..."
backup_verify_hmac "$BACKUP_FILE"
openssl enc -d -aes-256-cbc -pbkdf2 -pass env:BACKUP_ENCRYPTION_KEY -in "$BACKUP_FILE" \
    | gunzip \
    | "${COMPOSE[@]}" exec -T db \
        psql -v ON_ERROR_STOP=1 --single-transaction -U "$SU_USER" "$RESTORE_DB"
echo "DB-Import abgeschlossen."

# Verifikation gegen den signierten Referenzstand. Erfolg wird erst nach diesem
# Abgleich gemeldet; ein unvollstaendiger Import fuehrt nie zur Umschaltung.
echo "Verifiziere den eingespielten Stand gegen das Manifest..."
VERIFY_FAILED=0
for tbl in "${BACKUP_SET_TABLES[@]}"; do
    RESTORED_COUNT=$(db_psql -d "$RESTORE_DB" -t -A -c "SELECT COUNT(*) FROM ${tbl};" 2>/dev/null \
        | tr -d '[:space:]' || true)
    EXPECTED_COUNT="${BACKUP_SET_COUNTS[$tbl]}"
    if [[ ! "$RESTORED_COUNT" =~ ^[0-9]+$ ]]; then
        echo "  FEHLER ${tbl}: im Wiederherstellungsstand nicht abfragbar."
        VERIFY_FAILED=1
    elif [[ "$RESTORED_COUNT" -ne "$EXPECTED_COUNT" ]]; then
        echo "  FEHLER ${tbl}: Restore=${RESTORED_COUNT}, Manifest=${EXPECTED_COUNT}."
        VERIFY_FAILED=1
    else
        echo "  OK ${tbl}: ${RESTORED_COUNT} Zeilen (Manifest ${EXPECTED_COUNT})."
    fi
done
if [[ "$VERIFY_FAILED" -ne 0 ]]; then
    echo "FEHLER: Wiederhergestellter Stand passt nicht zum Manifest — keine Umschaltung." >&2
    exit 1
fi
echo "Verifikation bestanden: Wiederherstellungsstand entspricht dem Manifest."

# Warn before a database with attachments goes live without their archive (Refs
# #3342). Neither the warning nor the output of the check may name a file or an ID.
MISSING_MEDIA_ACCEPTED=0
warn_missing_media() {
    local rows="$1" total missing="" counter status=3 checked=0
    total=$(printf '%s\n' "$rows" | wc -l)
    # Checked on the host first: an invalid path also stops the run if the container does not start.
    backup_attachment_paths_valid "$rows" || checked=$?
    if [[ "$checked" -eq 0 ]]; then
        status=0
        counter=$(cat "${SCRIPT_DIR}/lib/count_missing_attachments.py")
        missing=$("${COMPOSE[@]}" run --rm --entrypoint python3 -T maintenance -c "$counter" 2>/dev/null <<<"$rows") || status=$?
    elif [[ "$checked" -ne 1 ]]; then
        echo "ERROR: could not check the attachment paths of the restored database; not switching over." >&2
        echo "  The check needs grep on this host. The previous database stays active." >&2
        return 1
    fi
    if [[ "$status" -eq 3 ]]; then
        echo "ERROR: the restored database lists an attachment with an invalid path; not switching over." >&2
        echo "  --accept-missing-media does not cover this. The previous database stays active." >&2
        return 1
    fi
    echo "WARNUNG: --accept-missing-media: Kein Medienarchiv zum Satz. Anhänge in der wiederhergestellten Datenbank: ${total}." >&2
    if [[ "$status" -eq 0 && "$missing" =~ ^[0-9]+$ ]]; then
        echo "  Davon fehlen im vorhandenen Medien-Volume: ${missing}. Der Inhalt der übrigen Dateien wurde nicht geprüft." >&2
    else
        echo "  Das vorhandene Medien-Volume wurde nicht geprüft." >&2
    fi
    MISSING_MEDIA_ACCEPTED=1
}

# Medien-Staging (Refs #720): neben dem aktiven App-Pfad entpacken und jede
# Anhangzeile des WIEDERHERGESTELLTEN Stands gegen das Staging pruefen. Der
# bisherige Bestand bleibt bis zur Aktivierung unangetastet.
if [[ -n "$MEDIA_FILE" ]]; then
    MEDIA_STAGE="${MEDIA_ROOT_CONTAINER}.restore.$$"
    MEDIA_OLD="${MEDIA_ROOT_CONTAINER}.old.$$"

    echo "Prüfe Integrität des Medien-Backups erneut unmittelbar vor der Nutzung (HMAC)..."
    backup_verify_hmac "$MEDIA_FILE"

    media_exec rm -rf "$MEDIA_STAGE" "$MEDIA_OLD"
    media_exec mkdir -p "$MEDIA_STAGE"
    MEDIA_STAGED=1
    echo "Entpacke Medien-Backup nach ${MEDIA_STAGE} ..."
    if ! openssl enc -d -aes-256-cbc -pbkdf2 -pass env:BACKUP_ENCRYPTION_KEY -in "$MEDIA_FILE" \
        | gunzip \
        | "${COMPOSE[@]}" run --rm --entrypoint tar -T maintenance -C "$MEDIA_STAGE" --strip-components=1 -xf -; then
        media_exec rm -rf "$MEDIA_STAGE"
        echo "FEHLER: Medien-Backup konnte nicht vollstaendig entpackt werden." >&2
        exit 1
    fi

    # Jede restaurierte Anhangzeile muss am konfigurierten App-Pfad eine Datei
    # besitzen. Erst nach diesem fail-closed Abgleich wird der Bestand getauscht.
    checker=$(cat "${SCRIPT_DIR}/lib/check_attachments.py")
    backup_attachment_rows db_psql -d "$RESTORE_DB" \
        | "${COMPOSE[@]}" run --rm --entrypoint python3 -T maintenance -c "$checker" "$MEDIA_STAGE"
else
    # Same rule as step 6 of restore-drill.sh: a set without a media archive is
    # complete only if the restored database has no attachments (Refs #3342).
    if ! attachment_rows=$(backup_attachment_rows db_psql -d "$RESTORE_DB"); then
        echo "ERROR: could not read the attachments of the restored database; not switching over." >&2
        echo "  The previous database stays active." >&2
        exit 1
    fi
    if [[ "$ACCEPT_MISSING_MEDIA" -eq 1 ]]; then
        if [[ -z "$attachment_rows" ]]; then
            echo "Die wiederhergestellte Datenbank enthält keine Anhänge; das Medienarchiv wird nicht gebraucht."
        else
            warn_missing_media "$attachment_rows"
        fi
    elif [[ -n "$attachment_rows" ]]; then
        checker=$(cat "${SCRIPT_DIR}/lib/check_attachments.py")
        if ! "${COMPOSE[@]}" run --rm --entrypoint python3 -T maintenance -c "$checker" /dev/null <<<"$attachment_rows"; then
            echo "ERROR: the restored database lists $(wc -l <<<"$attachment_rows") attachment(s), but this backup set has no media archive; not switching over." >&2
            echo "  The previous database stays active. Restore a set that includes the media archive (*_media.tar.gz.enc)." >&2
            echo "  Only if the archive is lost for good and the media volume still exists, repeat with --accept-missing-media." >&2
            exit 1
        fi
    fi
fi

# --- Schreibruhe + Umschaltung ---------------------------------------------
# Erst jetzt wird der bisherige Bestand angefasst. Ohne gestoppte Schreiber
# schlaegt das Umbenennen an offenen Verbindungen fehl — und ein Schreibzugriff
# zwischen Pruefung und Umschaltung waere nach dem Restore verloren.
echo "Stoppe schreibende Dienste (Schreibruhe fuer die Umschaltung)..."
"${COMPOSE[@]}" stop web cron < /dev/null
db_psql -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ('${POSTGRES_DB}', '${RESTORE_DB}') AND pid <> pg_backend_pid();" > /dev/null

# Only an empty result from a successful query means there is no previous database.
if ! TARGET_EXISTS=$(db_psql -d postgres -t -A -c "SELECT 1 FROM pg_database WHERE datname = '${POSTGRES_DB}';") \
    || [[ -n "$TARGET_EXISTS" && "$TARGET_EXISTS" != "1" ]] \
    || ! advance_quick_exit_revisions; then
    echo "ERROR: could not advance the quick-exit revisions; not switching over. The previous database stays in place, web and cron stay stopped." >&2
    exit 1
fi
SWITCH_PENDING=1
if [[ "$TARGET_EXISTS" == "1" ]]; then
    echo "Sichere bisherigen Datenbankstand als '${OLD_DB}' ..."
    # Flag VOR der Umbenennung: ein Abbruch unmittelbar danach darf den
    # Rueckholpfad nicht verlieren (der Trap prueft die Sicherung ohnehin).
    OLD_DB_KEPT=1
    db_psql -d postgres -c "ALTER DATABASE \"${POSTGRES_DB}\" RENAME TO \"${OLD_DB}\";" > /dev/null
fi
echo "Schalte auf den verifizierten Wiederherstellungsstand um..."
if ! db_psql -d postgres -c "ALTER DATABASE \"${RESTORE_DB}\" RENAME TO \"${POSTGRES_DB}\";" > /dev/null; then
    if [[ "$OLD_DB_KEPT" -eq 1 ]]; then
        db_psql -d postgres -c "ALTER DATABASE \"${OLD_DB}\" RENAME TO \"${POSTGRES_DB}\";" > /dev/null || true
    fi
    echo "FEHLER: Umschalten auf den Wiederherstellungsstand fehlgeschlagen — Ziel unveraendert." >&2
    exit 1
fi
SWITCHED=1
RESTORE_PHASE="database_activated"
SWITCH_PENDING=0
echo "DB-Wiederherstellung abgeschlossen."

if [[ -n "$HWM_FILE" ]]; then
    echo "Spiele Audit-HWM ${HWM_FILE##*/} nach ${DJANGO_AUDIT_HWM_PATH} ..."
    RESTORE_PHASE="anchor_activation"
    validate_or_install_hwm install
    RESTORE_PHASE="anchor_activated"
    echo "Audit-HWM wiederhergestellt: ${HWM_FILE##*/}"
fi

# Medien-Aktivierung: ein einziger Tausch im Medien-Volume, mit Ruecknahme bei
# Fehlschlag. Laeuft im maintenance-Container, weil web fuer die Schreibruhe
# gestoppt ist.
if [[ -n "$MEDIA_FILE" ]]; then
    RESTORE_PHASE="media_activation"
    if ! "${COMPOSE[@]}" run --rm --entrypoint sh -T maintenance -c '
        set -eu
        stage="$1"; live="$2"; old="$3"
        if [ -e "$live" ]; then
            mv "$live" "$old"
        fi
        if ! mv "$stage" "$live"; then
            if [ -e "$old" ]; then
                mv "$old" "$live"
            fi
            exit 1
        fi
        rm -rf "$old"
    ' sh "$MEDIA_STAGE" "$MEDIA_ROOT_CONTAINER" "$MEDIA_OLD" < /dev/null; then
        echo "FEHLER: Validierter Medienbestand konnte nicht aktiviert werden." >&2
        exit 1
    fi
    MEDIA_STAGED=0
    RESTORE_PHASE="media_activated"
    echo "Medien-Wiederherstellung abgeschlossen."
fi

if [[ "$OLD_DB_KEPT" -eq 1 ]]; then
    echo "Bisheriger Datenbankstand gesichert als: ${OLD_DB}"
    echo "  Nach erfolgreicher Abnahme loeschbar: DROP DATABASE \"${OLD_DB}\";"
fi
if [[ "$MISSING_MEDIA_ACCEPTED" -eq 1 ]]; then
    echo "Medien wurden nicht wiederhergestellt: Anhänge prüfen und ein neues Backup erstellen (docs/disaster-recovery.md § 6, Medienarchiv verloren)."
    echo "  Dieser Lauf belegt keine Wiederherstellung von Medien: mark_restore_verified ohne --media-scope aufrufen."
fi
echo "web und cron sind gestoppt. Beachten Sie docs/disaster-recovery.md § 6 Schritt 4b."
if [[ -n "$HWM_FILE" ]]; then
    echo "Im Wartungsdienst verify_audit_chain --require-anchor ausführen. Nur bei Erfolg migrieren und nach erfolgreicher Migration den Stack starten."
else
    echo "Kein Audit-Anker eingespielt. Lassen Sie die Schreiber gestoppt und klären Sie die Wiederherstellung des Ankers."
fi
RESTORE_COMPLETE=1
echo "RESTORE-SATZ WIEDERHERGESTELLT: ${BACKUP_TIMESTAMP}"
