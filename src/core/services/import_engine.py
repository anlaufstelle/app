"""CSV-Import-Engine (M4 Strang A, Refs #1060).

Der Importer schreibt **nie direkt auf Modelle**, sondern ausschliesslich ueber
:func:`~core.services.client.create_client` und
:func:`~core.services.events.create_event`. Damit kommen Feldverschluesselung,
Kontaktstufen-Gates, ``EventHistory``, Activity-Feed und Audit-Trail
automatisch mit — ein ``bulk_create``-Pfad haette sie alle umgangen.

Kernentscheidungen
------------------

**Ein Codepfad fuer Probelauf und Uebernahme.** :func:`run_import` laeuft in
beiden Faellen identisch; nur am Ende wird bei ``commit=False`` (und bei
Fehlern auch mit ``commit=True``) per ``transaction.set_rollback(True)``
zurueckgerollt. Ohne diese Gleichheit driftet die Validierung des Probelaufs
irgendwann von der echten Uebernahme ab. Weil alles rollt, verschwinden auch
die Audit-/Activity-/History-Zeilen der Einzel-Services wieder — genau das ist
gewollt und in ``test_import_engine.py`` gepinnt.

**Ein Savepoint je Zeile.** Ohne inneres ``transaction.atomic()`` vergiftet der
erste ``IntegrityError`` (Pseudonym-Duplikat) die aeussere Transaktion, und der
Probelauf koennte nur den ersten Fehler melden statt aller.

**Uebernahme ist all-or-nothing.** Ein Lauf mit ``commit=True`` uebernimmt nur,
wenn KEINE Zeile scheitert; sonst rollt er zurueck und bleibt ``VALIDATED``.
Teilimporte waeren in einem Klientendatensatz nicht nachvollziehbar reparierbar.

**No cell values in the report.** ``result_json`` holds per error only the row
number, the column name, the error code and a message. That message is either a
text of the fixed catalog :data:`ERROR_MESSAGES`, which never takes a value, or
one from the service layer; :func:`_pii_safe_message` replaces the latter when
it reproduces a cell value of the row. The classification
``core_importjob.result_json = non_pii`` in ``src/tests/_residue_expectations.py``
depends on this invariant.

**Was v1 NICHT kann** (bewusst): kein Upsert/Update (bestehendes Pseudonym =
Zeilenfehler), kein Teilimport, keine Fall-Zeilen, keine FILE-Felder als Ziel,
keine anonymen Ereignisse (``client_pseudonym`` ist Pflicht) und keine
Hintergrund-Jobs — stattdessen das Zeilen-Limit :data:`MAX_ROWS`.
"""

from __future__ import annotations

import csv
import io
import logging
import math
import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, cast

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.constants import DATA_JSON_PREFIX
from core.models import AuditLog, Client, DocumentType, FieldTemplate, ImportJob
from core.services.audit import audit_event
from core.services.client import create_client
from core.services.compliance import allowed_sensitivities_for_user
from core.services.dynamic_data import build_field_template_lookup
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.events import create_event

# ``_facility_dir`` ist die EINE Definition des Facility-Speicherlayouts
# (``MEDIA_ROOT/<facility-pk>/``); ein zweiter Pfadbau hier waere eine stille
# Drift-Quelle, sobald das Layout sich aendert.
from core.services.file_vault import _facility_dir, decrypt_file_stream, encrypt_field, encrypt_file
from core.services.file_vault.policy import (
    StorageQuotaBackstopError,
    check_import_storage_quota_at_commit,
    enforce_storage_quota,
    refuse_deleted_account,
)
from core.services.fk_locks import fk_lock_targets, fk_values_of, lock_fk_targets
from core.services.system.field_types import get_spec
from core.utils.clock_change import clock_before_trailing_words, is_skipped, runs_twice, split_pass_name
from core.utils.contact_date import (
    CONTACT_DATE_OUT_OF_RANGE,
    CONTACT_DATE_OUT_OF_RANGE_MESSAGE,
    is_supported_contact_date,
)

logger = logging.getLogger(__name__)

#: Harte Obergrenzen. Der Commit laeuft synchron im Request (kein Queue-Backend
#: im Stack) — das Zeilen-Limit ersetzt die fehlende Hintergrund-Verarbeitung.
MAX_ROWS = 1000
MAX_BYTES = 5 * 1024 * 1024
#: Nach so vielen Tagen raeumt ``enforce_retention`` einen liegengebliebenen
#: Lauf ab (Upload ist PII und darf nicht unbegrenzt herumliegen).
STALE_DAYS = 7

#: Zeilen der Vorschau in Schritt 1/2 des Wizards.
PREVIEW_ROWS = 5

#: Unterstuetzte Encodings (Reihenfolge = Fallback-Kette). Die Auswahlliste des
#: Upload-Formulars leitet sich davon ab (``core/forms/import_data.py``).
SUPPORTED_ENCODINGS = ("utf-8-sig", "cp1252")

_ENCODING_CANDIDATES = SUPPORTED_ENCODINGS
_SNIFF_DELIMITERS = ";,\t|"
_DEFAULT_DELIMITER = ";"

#: The line above the header of the own event list, exactly as
#: ``services/system/export.py`` writes it: facility, user and the export time in
#: UTC (Refs #3353). A spreadsheet that saves the file again fills the line up
#: with empty cells. The name part ends its search at the first separator, so a
#: long line costs one pass.
_OWN_INFO_LINE_RE = re.compile(
    r"""(?P<quote>"?)\#\ Export:\ (?>(?:[^"\r\n]|"")*?\ \|\ )(?:[^"\r\n]|"")*
        \ \|\ [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{6})?\+00:00(?P=quote)
        (?:(?P<delimiter>[;,\t|])(?P=delimiter)*)?(?=[\r\n])""",
    re.VERBOSE,
)

_TRUE_VALUES = frozenset({"ja", "j", "true", "wahr", "1", "x", "yes", "y"})
_FALSE_VALUES = frozenset({"nein", "n", "false", "falsch", "0", "no"})

#: Deutsche Tausendertrennung OHNE Dezimalkomma (``1.500``, ``12.345.678``).
#: Bewusst eng: nur exakte Dreiergruppen gelten als Trennung, alles andere
#: bleibt Dezimalpunkt (siehe :func:`_coerce_number`). Die erste Gruppe darf
#: nicht ``0`` sein — ``0.500`` ist nie eine deutsche Gruppierung, sondern
#: ein Dezimalbruch (S5-Restluecke N4, Refs #1060).
_GROUPED_RE = re.compile(r"^[+-]?[1-9]\d{0,2}(\.\d{3})+$")

_DATE_FORMATS = ("%d.%m.%Y", "%d.%m.%y")
_DATETIME_FORMATS = ("%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y")
_TIME_FORMATS = ("%H:%M", "%H:%M:%S")

#: Headers of the own event list and their targets, one set per language the
#: export writes (Refs #3353). Files outlive a changed translation: add a set,
#: never remove one. The columns of the field templates are left to the user;
#: their values do not all survive the way back (masked cells, numbers such as
#: ``1.234``).
_OWN_LIST_TARGETS = (
    {"Datum": "occurred_at", "Uhrzeit": "occurred_time", "Person": "client_pseudonym"},
    {"Date": "occurred_at", "Time": "occurred_time", "Person": "client_pseudonym"},
)

#: Header of the document type column in the same lists, in the same order.
_OWN_LIST_TYPE_COLUMNS = ("Dokumentationstyp", "Document type")

#: Fester Meldungskatalog. Bewusst OHNE Interpolation von Zellwerten — der
#: Fehlerbericht landet in ``result_json`` und ist als ``non_pii``
#: klassifiziert. Die Spalte steht separat im Bericht.
ERROR_MESSAGES: dict[str, Any] = {
    "required_missing": _("Pflichtfeld ist leer."),
    "invalid_number": _("Wert ist keine gültige Zahl."),
    "invalid_date": _("Wert ist kein gültiges Datum (erwartet: TT.MM.JJJJ oder JJJJ-MM-TT)."),
    "invalid_datetime": _("Wert ist kein gültiger Zeitpunkt (erwartet: TT.MM.JJJJ [HH:MM])."),
    CONTACT_DATE_OUT_OF_RANGE: CONTACT_DATE_OUT_OF_RANGE_MESSAGE,
    "dst_ambiguous": _(
        "Diese Uhrzeit gibt es am Tag der Zeitumstellung zweimal. Bitte dahinter „Sommerzeit“ (erste Stunde) "
        "oder „Winterzeit“ (zweite Stunde) ergänzen."
    ),
    "dst_nonexistent": _("Diese Uhrzeit gibt es nicht: Bei der Umstellung auf Sommerzeit überspringt die Uhr sie."),
    "invalid_time": _("Wert ist keine gültige Uhrzeit (erwartet: HH:MM)."),
    "time_conflict": _(
        "Der Zeitpunkt der Zeile enthält bereits eine andere Uhrzeit. Bitte in der Datei nur eine der beiden angeben."
    ),
    "invalid_boolean": _("Wert ist kein Ja/Nein-Wert."),
    "invalid_option": _("Wert ist keine zulässige Auswahl für dieses Feld."),
    "unknown_client": _("Zu diesem Pseudonym gibt es in der Einrichtung keine Person."),
    "duplicate": _("Die Zeile verletzt eine Eindeutigkeitsregel (z. B. bereits vergebenes Pseudonym)."),
    "validation": _("Die fachliche Prüfung hat die Zeile abgelehnt."),
    "permission": _("Ihre Rolle darf diese Dokumentation nicht anlegen."),
    "invalid_value": _("Der Zeileninhalt ist für dieses Ziel nicht verwendbar."),
    "unexpected_error": _("Beim Import ist ein unerwarteter Fehler aufgetreten."),
}

_GENERIC_MESSAGE = _("Die Zeile konnte nicht übernommen werden.")


@dataclass(frozen=True)
class ImportTarget:
    """Ein waehlbares Zuordnungsziel im Mapping-Schritt."""

    key: str
    label: str
    required: bool = False


class _CellError(Exception):
    """Interner Zeilenfehler mit Fehlercode und (optional) Spaltenbezug."""

    def __init__(self, code: str, column: str | None = None):
        super().__init__(code)
        self.code = code
        self.column = column


@dataclass(frozen=True)
class _ClassifiedImportError:
    """Noch ungefilterte Klassifikationsdaten eines Zeilenfehlers.

    ``message`` darf Service-Text enthalten und muss vor Persistenz zwingend
    durch :func:`_error_entry` und damit den PII-Filter laufen.
    """

    column: str | None
    code: str
    message: str | None = None


# ---------------------------------------------------------------------------
# Datei-Handling
# ---------------------------------------------------------------------------


def _import_dir(facility) -> Path:
    """``MEDIA_ROOT/<facility-pk>/imports/`` — Ablage der verschluesselten Uploads."""
    return _facility_dir(facility) / "imports"


def import_file_path(job: ImportJob) -> Path:
    """Vollstaendiger Pfad der verschluesselten Quelldatei eines Laufs."""
    return _import_dir(job.facility) / job.storage_filename


def delete_import_file(job: ImportJob, *, raise_on_error: bool = False) -> None:
    """Delete the upload idempotently; optionally propagate filesystem failures."""
    if not job.storage_filename:
        return
    try:
        import_file_path(job).unlink(missing_ok=True)
    except OSError:
        if raise_on_error:
            raise
        logger.warning("Import-Datei konnte nicht geloescht werden: job=%s", job.pk)


def _pending_import_upload_bytes(facility) -> int:
    """Dateigroesse aller nicht-finalen Importlaeufe der Einrichtung."""
    filenames = (
        ImportJob.objects.for_facility(facility)
        .exclude(status__in=ImportJob.FINAL_STATUSES)
        .values_list("storage_filename", flat=True)
    )
    import_dir = _import_dir(facility)
    total = 0
    for storage_filename in filenames:
        if not storage_filename:
            continue
        try:
            total += (import_dir / storage_filename).stat().st_size
        except FileNotFoundError:
            continue
    return total


# Byte-Signaturen bekannter Binaerformate (#2128).
#
# Warum ueberhaupt hier: ``store_import_upload`` verschluesselt die Rohbytes
# direkt (``encrypt_file``) und umgeht damit die komplette File-Vault-Pipeline —
# also auch die Metadaten-Bereinigung aus #2128. Serverseitig begrenzte den
# Wizard bislang nichts auf CSV (das Formular hat nur ein clientseitiges
# ``accept``); ein BMP oder TIFF laesst sich als CP1252 dekodieren und von
# ``csv.reader`` als Kopfzeile akzeptieren. Damit haette #2128 einen
# Bild-Bypass in einem zweiten Speicherpfad gehabt.
#
# Bewusst Signaturen statt libmagic: der Import-Pfad darf nicht von der
# System-Bibliothek ``libmagic1`` abhaengen (die File-Vault-Tests skippen ohne
# sie). Bewusst KEINE 2-Byte-Praefixe ohne Gegenprobe — ``BM`` allein wuerde
# eine CSV mit der Spalte „BMI" abweisen; deshalb prueft der BMP-Eintrag
# zusaetzlich das Dateigroessen-Feld des Headers.
_BINARY_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "PNG"),
    (b"\xff\xd8\xff", "JPEG"),
    (b"GIF87a", "GIF"),
    (b"GIF89a", "GIF"),
    (b"II*\x00", "TIFF"),
    (b"MM\x00*", "TIFF"),
    (b"%PDF-", "PDF"),
    (b"PK\x03\x04", "ZIP/Office"),
    (b"\x1f\x8b", "GZIP"),
    (b"\x7fELF", "ELF"),
    (b"\xd0\xcf\x11\xe0", "Office-97"),
)


def _binary_kind(raw: bytes) -> str | None:
    """Name des erkannten Binaerformats — ``None``, wenn es Text sein kann.

    Drei Erkennungswege, absteigend nach Spezifitaet:

    1. Feste Signaturen (:data:`_BINARY_SIGNATURES`).
    2. RIFF-Container (WebP/WAV/AVI): ``RIFF`` + Formatkennung an Offset 8.
    3. Ein ``NUL``-Byte irgendwo im Inhalt. Keines der unterstuetzten
       Encodings (``utf-8-sig``, ``cp1252``) erzeugt aus einer echten
       Tabellenkalkulations-Ausgabe ein Nullbyte; jedes Binaerformat hat
       welche. Das faengt auch BMP, dessen 2-Byte-Signatur allein zu
       unspezifisch waere.
    """
    for signature, kind in _BINARY_SIGNATURES:
        if raw.startswith(signature):
            return kind
    if raw[:4] == b"RIFF" and len(raw) >= 12:
        return raw[8:12].decode("ascii", "replace").strip() or "RIFF"
    if b"\x00" in raw:
        return "Binaerdatei"
    return None


def _reject_binary_upload(raw: bytes) -> None:
    """Weist Uploads ab, die keine Textdatei sein koennen (#2128).

    Bewusst eine gewoehnliche Formular-``ValidationError`` und **kein**
    ``SECURITY_VIOLATION``: die haeufigste Ursache ist eine versehentlich
    gewaehlte Excel- oder Bilddatei, kein Angriff. Die Meldung nennt das
    erkannte Format, damit die Anwendungsbetreuung weiss, was schiefging.
    """
    kind = _binary_kind(raw)
    if kind is None:
        return
    raise ValidationError(
        _("Die Datei ist keine Textdatei (erkannt: %(kind)s). Bitte exportieren Sie die Daten als CSV.")
        % {"kind": kind},
    )


def _read_upload(uploaded_file) -> bytes:
    """Liest den Upload vollstaendig ein — nach Groessenpruefung.

    Die Groesse wird VOR der Voll-Pufferung geprueft (Memory-DoS-Schutz, wie in
    ``file_vault.policy.enforce_upload_size``). 5 MiB im Speicher sind fuer den
    zweifachen Bedarf (Parsen + Verschluesseln) vertretbar und ersparen einen
    Temp-Datei-Zwischenschritt.

    Danach wird der Inhalt auf Textfaehigkeit geprueft
    (:func:`_reject_binary_upload`, Refs #2128): dieser Pfad verschluesselt die
    Rohbytes direkt und umgeht die File-Vault-Pipeline samt
    Metadaten-Bereinigung — er muss deshalb selbst dafuer sorgen, dass hier nur
    Text landet.
    """
    size = getattr(uploaded_file, "size", None)
    if size is not None and size > MAX_BYTES:
        raise ValidationError(
            _("Die Datei ist zu groß (maximal %(mb)s MB).") % {"mb": MAX_BYTES // (1024 * 1024)},
        )
    raw = uploaded_file.read()
    if len(raw) > MAX_BYTES:
        raise ValidationError(
            _("Die Datei ist zu groß (maximal %(mb)s MB).") % {"mb": MAX_BYTES // (1024 * 1024)},
        )
    # #2128: erst hier, nach der Groessenpruefung — die Signatur
    # zu lesen setzt die Bytes voraus, und eine Riesendatei soll dafuer nicht
    # in den RAM.
    _reject_binary_upload(raw)
    return raw


def _decode(raw: bytes, encoding: str) -> tuple[str, str]:
    """Dekodiert die Rohbytes; liefert ``(text, verwendetes_encoding)``.

    Deutsche Excel-Exporte sind der Hauptfall: ``utf-8-sig`` faengt das BOM ab,
    ``cp1252`` die Alt-Exporte. Ein explizit gewaehltes Encoding gewinnt.
    """
    candidates = (encoding,) if encoding else _ENCODING_CANDIDATES
    for candidate in candidates:
        try:
            return raw.decode(candidate), candidate
        except (UnicodeDecodeError, LookupError):
            continue
    raise ValidationError(_("Die Datei konnte weder als UTF-8 noch als Windows-1252 gelesen werden."))


def _own_info_line(text: str) -> re.Match[str] | None:
    """The information line of the own event list at the start of the file, if there is one."""
    return _OWN_INFO_LINE_RE.match(text)


def _sniff_delimiter(text: str) -> str:
    """Delimiter aus einer Textprobe raten; Semikolon als Rueckfallwert.

    ``csv.Sniffer`` ist fehlbar (einspaltige Dateien, Freitext mit Kommata) —
    deshalb gibt es im Upload-Formular den manuellen Override.

    The own event list needs no guess: it is written with commas, and a
    spreadsheet that saved it again shows its delimiter behind the line.
    """
    info_line = _own_info_line(text)
    if info_line is not None:
        return info_line["delimiter"] or ","
    try:
        return csv.Sniffer().sniff(text[:4096], delimiters=_SNIFF_DELIMITERS).delimiter
    except csv.Error:
        return _DEFAULT_DELIMITER


def _parse_csv_header(reader: Iterator[list[str]]) -> list[str]:
    """Liest und normalisiert die Kopfzeile eines CSV-Readers."""
    try:
        header = [column.strip() for column in next(reader)]
    except StopIteration:
        raise ValidationError(_("Die Datei enthält keine Kopfzeile.")) from None
    _validate_csv_header(header)
    return header


def _validate_csv_header(header: list[str]) -> None:
    """Validiert Vollständigkeit und Eindeutigkeit normalisierter Überschriften."""
    if not header or all(not column for column in header):
        raise ValidationError(_("Die Datei enthält keine Kopfzeile."))
    if any(not column for column in header):
        raise ValidationError(_("Jede Spalte der Kopfzeile braucht eine Überschrift."))
    if len(set(header)) != len(header):
        raise ValidationError(_("Die Kopfzeile enthält doppelte Spaltenüberschriften."))


def _csv_parse_error(line: int, record: int) -> ValidationError:
    """Return a structural error containing positions only, never cell values."""
    return ValidationError(
        _(
            "Die Datei konnte nicht als CSV gelesen werden (Fehler in Zeile %(line)s, Datensatz %(record)s). "
            "Bitte Anführungszeichen und Zeilenumbrüche innerhalb von Feldern prüfen."
        )
        % {"line": line, "record": record}
    )


def _parse_csv_rows(reader: Any, width: int, header_record: int = 1) -> list[tuple[int, list[str]]]:
    """Read complete records, checking width before skipping empty records.

    Each kept row carries its record number (header = 1, or 2 below the
    information line of the own event list). That is the row a
    spreadsheet shows: a skipped empty record counts, a line break inside a
    quoted cell does not (unlike ``reader.line_num``).
    """
    rows: list[tuple[int, list[str]]] = []
    record = header_record
    while True:
        record += 1
        try:
            row = next(reader)
        except StopIteration:
            return rows
        except csv.Error as exc:
            raise _csv_parse_error(reader.line_num, record) from exc
        # A physically blank line is allowed; empty cells still have a width.
        if not row:
            continue
        if len(row) != width:
            raise ValidationError(
                _(
                    "Die CSV-Zeile hat eine andere Spaltenanzahl als die Kopfzeile "
                    "(Zeile %(line)s, Datensatz %(record)s: %(actual)s statt %(expected)s Spalten)."
                )
                % {"line": reader.line_num, "record": record, "actual": len(row), "expected": width}
            )
        if not any((cell or "").strip() for cell in row):
            continue
        rows.append((record, list(row)))
        if len(rows) > MAX_ROWS:
            raise ValidationError(_("Die Datei hat mehr als %(max)s Datenzeilen.") % {"max": MAX_ROWS})


def _validate_csv_quote_positions(text: str, delimiter: str) -> None:
    """Check quotes in the original text, including unquoted fields."""
    state = "field_start"
    record = 1
    line = 1
    for line, physical_line in enumerate(io.StringIO(text, newline=""), start=1):
        previous_cr = False
        for char in physical_line:
            if char == "\n" and previous_cr:
                previous_cr = False
                continue
            previous_cr = char == "\r"
            if state == "quoted":
                if char == '"':
                    state = "closed"
                continue
            if state == "closed" and char == '"':
                state = "quoted"
            elif char == delimiter:
                state = "field_start"
            elif char in "\r\n":
                state = "field_start"
                record += 1
            elif state == "field_start" and char == '"':
                state = "quoted"
            elif char == '"' or state == "closed":
                raise _csv_parse_error(line, record)
            else:
                state = "unquoted"
    if state == "quoted":
        raise _csv_parse_error(line, record)


def _parse_csv(text: str, delimiter: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """Validate the entire CSV before returning any numbered records for import."""
    header_record = 1
    info_line = _own_info_line(text)
    if info_line is not None:
        # Refs #3353: the emptied line stays, so lines and records still count it.
        text = text[info_line.end() :]
        header_record = 2
    _validate_csv_quote_positions(text, delimiter)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
    try:
        if info_line is not None:
            next(reader)
        header = _parse_csv_header(reader)
    except csv.Error as exc:
        raise _csv_parse_error(reader.line_num, header_record) from exc
    return header, _parse_csv_rows(reader, len(header), header_record)


# ---------------------------------------------------------------------------
# Upload + Lesen
# ---------------------------------------------------------------------------


def _lock_job_fk_rows(job) -> None:
    """Take SHARED before FK targets and the quota/audit lock (Refs #2259, #2525).

    Deferred FK checks require KEY SHARE through commit. Taking the protection
    gate after those row locks can deadlock with a gated type rename, even if
    the gate itself locks no rows. Derive all targets from model metadata and
    preserve their table/PK order and KEY SHARE strength (Refs #2337). The
    account of the uploading person is the exception: the check at commit locks
    it behind the chain lock, see :mod:`core.services.fk_locks` (Refs #3356).
    """
    if connection.vendor != "postgresql":
        return
    from core.services.dynamic_protection import lock_dynamic_protection

    lock_dynamic_protection(job.facility_id)
    lock_fk_targets(fk_lock_targets(ImportJob, fk_values_of(job)))


def store_import_upload(
    facility,
    user,
    uploaded_file,
    *,
    target_type: str,
    document_type=None,
    delimiter: str = "",
    encoding: str = "",
) -> ImportJob:
    """Nimmt eine CSV entgegen, legt sie verschluesselt ab und erzeugt den Lauf.

    Reihenfolge bewusst: erst Limits + Parsbarkeit pruefen (sonst entstuende
    eine unbrauchbare ``.enc``-Datei auf der Disk), dann verschluesselt
    schreiben, dann die Zeile persistieren. Scheitert der DB-Write, wird die
    Datei wieder entfernt (Muster ``file_vault.storage.commit_staged_upload``).

    **Speicherkontingent in zwei Stufen** (Refs #2259, Muster Refs #2178): Der
    Vorab-Check (:func:`~core.services.file_vault.policy.enforce_storage_quota`)
    bleibt die billige Frühabweisung — lockfrei, vor der Verschluesselung. Er
    **entscheidet nicht**: zwischen ihm und der Jobzeile liegt die
    Verschluesselung, gleichzeitige Uploads sehen dort denselben alten Stand.
    Entschieden wird unter der Sperre der Einrichtung unmittelbar vor
    ``job.save()``
    (:func:`~core.services.file_vault.policy.check_import_storage_quota_at_commit`).
    Gerechnet wird dort ueber den gemeinsamen Verbrauchsrechner — Anhaenge
    **und** offene Importdateien —, sodass beide Speicherpfade der Einrichtung
    dieselbe Summe sehen. Die Ablehnung ist derselbe ``ValidationError`` mit
    demselben Text wie der Vorab-Check; die Rechenschaftszeile
    ``ATTACHMENT_QUOTA_EXCEEDED``/``ImportJob`` entsteht NACH dem Rollback.

    **Sperrfolge:** Dieser Pfad fasst keine bestehende Owner- oder
    Anhangszeile an (er legt eine neue ``ImportJob``-Zeile an). Was er
    unvermeidlich sperrt, sind die FK-Ziele dieser Zeile: die aufgeschobene
    Fremdschluessel-Pruefung nimmt beim COMMIT auf jede von ihnen eine
    ``FOR KEY SHARE``-Sperre. Genau deshalb steht :func:`_lock_job_fk_rows`
    VOR dem Ketten-/Kontingent-Lock — so ist die einrichtungsweite Reihenfolge
    „erst Zeilen, dann Ketten-Lock" (Refs #2260) eingehalten und unter dem
    Ketten-Lock kommt keine erstmalige Zeilensperre mehr hinzu. The account of
    the uploading person is the exception: the check at COMMIT locks it behind
    the chain lock, because an account change locks its row and the chain in the
    other order, see :mod:`core.services.fk_locks` (Refs #3356). Die Folge
    lautet: FK-Zielzeilen → Ketten-/Kontingent-Lock → ``job.save()``.

    Der Originaldateiname wird NUR verschluesselt persistiert und taucht auch im
    Audit-Detail nicht auf — Dateinamen tragen in der Praxis Klientenbezug.
    """
    raw = _read_upload(uploaded_file)
    text, used_encoding = _decode(raw, encoding)
    used_delimiter = delimiter or _sniff_delimiter(text)
    header, rows = _parse_csv(text, used_delimiter)

    job = ImportJob(
        facility=facility,
        created_by=user,
        target_type=target_type,
        document_type=document_type,
    )
    # Fail-loud VOR jedem Dateischreiben: ein Ereignis-Lauf ohne Typ oder mit
    # fremdem/unpassendem Typ ist nicht ausfuehrbar.
    job.clean()

    enforce_storage_quota(
        facility,
        uploaded_file,
        owner=None,
        user=user,
        pending_bytes=_pending_import_upload_bytes(facility),
        target_type="ImportJob",
    )

    storage_filename = f"{uuid.uuid4()}.enc"
    output_path = _import_dir(facility) / storage_filename
    # A4.5-Muster: Chunks an die Storage-ID binden (v2-Format).
    try:
        encrypt_file(io.BytesIO(raw), output_path, file_id=storage_filename)
    except Exception:
        # A failed write (e.g. the directory sync) must not leave a half-written ``.enc`` behind.
        output_path.unlink(missing_ok=True)
        raise
    try:
        job.storage_filename = storage_filename
        job.original_filename_encrypted = encrypt_field(getattr(uploaded_file, "name", "") or "import.csv")
        job.mapping_json = {"columns": {}, "delimiter": used_delimiter, "encoding": used_encoding}
        with transaction.atomic():
            # #2259: die FK-Ziele der Jobzeile ZUERST — die aufgeschobene
            # FK-Pruefung des Inserts sperrt sie sonst erstmals unter dem
            # Ketten-Lock und dreht die einrichtungsweite Ordnung um.
            # The account is left out on purpose (Refs #3356).
            _lock_job_fk_rows(job)
            # #2259: fail-closed Backstop VOR der Jobzeile — dieselbe Stufe, die
            # Anhaenge seit #2178 haben, und dieselbe Sperre der Einrichtung.
            # Der Vorab-Check oben liegt ausserhalb jeder Transaktion und spart
            # nur Arbeit: zwei gleichzeitige Uploads sehen dort denselben alten
            # Stand und ueberziehen das Kontingent gemeinsam um eine ganze
            # Importdatei. Gerechnet wird auf der TATSAECHLICHEN Groesse der
            # verschluesselten Datei — genau der Groesse, die
            # ``_pending_import_upload_bytes`` fuer offene Laeufe wieder
            # aufsummiert.
            check_import_storage_quota_at_commit(facility, user, output_path.stat().st_size)
            job.save()
            # In one transaction: the account may be deleted meanwhile, and no
            # import may stay without its entry (Refs #3356).
            audit_event(
                AuditLog.Action.IMPORT_UPLOADED,
                user=user,
                facility=facility,
                target_obj=job,
                detail={
                    "target_type": job.target_type,
                    "rows": len(rows),
                    "columns": len(header),
                },
            )
    except StorageQuotaBackstopError as exc:
        output_path.unlink(missing_ok=True)
        if not connection.in_atomic_block:
            # Kein Aufrufer-``atomic()`` mehr offen (der Regelfall im Wizard):
            # der Rollback ist durch, die Rechenschaftszeile kann sofort und
            # dauerhaft geschrieben werden. Sonst traegt die Ausnahme die
            # Nutzdaten weiter nach oben und ``quota_backstop_audit_boundary``
            # schreibt sie am aeussersten Rand (Muster #2178).
            exc.write_audit()
        raise
    except Exception as exc:
        output_path.unlink(missing_ok=True)
        if isinstance(exc, IntegrityError) and not connection.in_atomic_block:
            refuse_deleted_account(user)
        raise
    return job


def _read_numbered_rows(job: ImportJob) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """Kopfzeile + alle Datenzeilen der (entschluesselten) Quelldatei, je mit Datensatznummer."""
    if not job.storage_filename:
        raise ValidationError(_("Zu diesem Importlauf gibt es keine Quelldatei mehr."))
    path = import_file_path(job)
    if not path.exists():
        raise ValidationError(_("Die hochgeladene Datei ist nicht mehr vorhanden."))
    raw = b"".join(decrypt_file_stream(path, file_id=job.storage_filename))
    mapping = job.mapping_json or {}
    text, _used = _decode(raw, mapping.get("encoding") or "")
    delimiter = mapping.get("delimiter") or _sniff_delimiter(text)
    return _parse_csv(text, delimiter)


def read_rows(job: ImportJob) -> tuple[list[str], list[list[str]]]:
    """Kopfzeile + alle Datenzeilen der (entschluesselten) Quelldatei."""
    header, numbered_rows = _read_numbered_rows(job)
    return header, [row for _number, row in numbered_rows]


def parse_preview(job: ImportJob, limit: int = PREVIEW_ROWS) -> dict[str, Any]:
    """Vorschau fuer Schritt 1/2: Spalten, erste ``limit`` Zeilen, Gesamtzahl."""
    header, rows = read_rows(job)
    return {"columns": header, "rows": rows[:limit], "total_rows": len(rows)}


# ---------------------------------------------------------------------------
# Zuordnungsziele
# ---------------------------------------------------------------------------


def _dynamic_templates(job: ImportJob) -> dict[str, FieldTemplate]:
    """``{slug: FieldTemplate}`` der zuordenbaren Zusatzfelder.

    FILE-Felder sind NIE dabei: Anhaenge haengen an einem Owner und laufen ueber
    die Upload-UI (Scan, Magic-Bytes, Versionskette) — ein CSV kann das nicht
    liefern. Inaktive Vorlagen bleiben ebenfalls draussen, wie im Formular.
    """
    document_type = job.document_type
    if document_type is None:
        return {}
    return {
        slug: template
        for slug, template in build_field_template_lookup(document_type, ordered=True).items()
        if template.field_type != FieldTemplate.FieldType.FILE and template.is_active
    }


def available_targets(job: ImportJob) -> list[ImportTarget]:
    """Alle zulaessigen Zuordnungsziele des Laufs (Reihenfolge = Anzeige).

    Dynamische Ziele sind bewusst nie ``required``: auch das Formular erzwingt
    ``FieldTemplate.is_required`` beim Anlegen ueber den Service-Layer nicht —
    eine strengere Mapping-Regel waere ein zweiter, abweichender Vertrag.
    """
    if job.target_type == ImportJob.TargetType.CLIENT:
        targets = [
            ImportTarget("pseudonym", gettext("Pseudonym"), required=True),
            ImportTarget("contact_stage", gettext("Kontaktstufe"), required=False),
            ImportTarget("age_cluster", gettext("Altersgruppe"), required=False),
        ]
    else:
        targets = [
            ImportTarget("occurred_at", gettext("Zeitpunkt"), required=True),
            ImportTarget("occurred_time", gettext("Uhrzeit"), required=False),
            ImportTarget("client_pseudonym", gettext("Pseudonym der Person"), required=True),
        ]
    targets.extend(
        ImportTarget(f"{DATA_JSON_PREFIX}{slug}", template.name, required=False)
        for slug, template in _dynamic_templates(job).items()
    )
    return targets


def suggested_mapping(job: ImportJob, header: list[str]) -> dict[str, str]:
    """Preselection for the headers of the own event list, empty for any other file.

    All three headers of one language must be there. A field template may bear a
    name of the other language ("Datum" in an English file); the fixed columns
    come first, so the leftmost date column decides.
    """
    if job.target_type != ImportJob.TargetType.EVENT:
        return {}
    language = _own_list_language(header)
    return {} if language is None else dict(_OWN_LIST_TARGETS[language])


def _own_list_language(header: list[str]) -> int | None:
    """Index of the header set of the own event list this file uses, ``None`` for any other file."""
    for column in header:
        for index, targets in enumerate(_OWN_LIST_TARGETS):
            if targets.get(column) == "occurred_at" and targets.keys() <= set(header):
                return index
    return None


type _MappingRule = tuple[Callable[[], bool], Callable[[], Any]]


def _raise_first_mapping_error(rules: tuple[_MappingRule, ...]) -> None:
    """Raised die Meldung des ersten zutreffenden Mapping-Prädikats."""
    for predicate, message in rules:
        if predicate():
            raise ValidationError(message())


def _validate_mapping_entry(
    column: str,
    target: str,
    header: list[str],
    known: dict[str, ImportTarget],
    assigned: set[str],
    *,
    persisted: bool = False,
) -> None:
    """Validiert eine nicht-leere Spaltenzuordnung in stabiler Fehlerreihenfolge."""
    _raise_first_mapping_error(
        (
            (
                lambda: column not in header,
                lambda: _("Die Spalte „%(column)s“ gibt es in der Datei nicht.") % {"column": column},
            ),
            (
                lambda: target not in known,
                lambda: (
                    _(
                        "Die Spalte „%(column)s“ verweist auf das nicht mehr verfügbare Zielfeld "
                        "„%(target)s“. Bitte prüfen Sie die Zuordnung im Zuordnungsschritt."
                    )
                    % {"column": column, "target": target}
                    if persisted
                    else _("„%(target)s“ ist kein zulässiges Zielfeld.") % {"target": target}
                ),
            ),
            (
                lambda: target in assigned,
                lambda: _("Das Zielfeld „%(target)s“ ist mehrfach zugeordnet.") % {"target": known[target].label},
            ),
        )
    )


def _validate_required_mappings(known: dict[str, ImportTarget], assigned: set[str]) -> None:
    """Prüft nach den Einzelzuordnungen, ob alle Pflichtziele belegt sind."""
    missing = [target.label for target in known.values() if target.required and target.key not in assigned]
    _raise_first_mapping_error(
        (
            (
                lambda: bool(missing),
                lambda: _("Diese Pflichtfelder brauchen eine Spalte: %(fields)s") % {"fields": ", ".join(missing)},
            ),
        )
    )


def apply_mapping(job: ImportJob, mapping: dict[str, str]) -> ImportJob:
    """Validiert und persistiert die Spalten→Ziel-Zuordnung.

    Eigene Validierung statt Vertrauen auf ``validate_data_json``: das droppt
    unbekannte Slugs nur mit einer Log-Warnung — ein falsch gemapptes Feld
    verschwaende sonst kommentarlos und der Import meldete Erfolg.
    """
    if job.is_final:
        raise ValidationError(_("Der Importlauf ist bereits abgeschlossen."))
    header, _rows = read_rows(job)
    known = {target.key: target for target in available_targets(job)}

    columns: dict[str, str] = {}
    assigned: set[str] = set()
    for column, raw_target in (mapping or {}).items():
        target = (raw_target or "").strip()
        if not target:
            continue
        _validate_mapping_entry(column, target, header, known, assigned)
        assigned.add(target)
        columns[column] = target

    _validate_required_mappings(known, assigned)

    job.mapping_json = {**(job.mapping_json or {}), "columns": columns}
    job.status = ImportJob.Status.MAPPED
    job.save(update_fields=["mapping_json", "status", "updated_at"])
    return job


# ---------------------------------------------------------------------------
# Wert-Koerzierung
# ---------------------------------------------------------------------------


def _coerce_number(raw: str, column: str | None):
    """Deutsches Dezimalkomma inkl. Tausenderpunkt (``1.234,50``, ``1.500``).

    **Konvention fuer den Punkt ohne Komma** (Refs #1060): als Tausendertrennung
    gilt ausschliesslich die exakte Gruppierungsform :data:`_GROUPED_RE`
    (``1.500``, ``12.345.678``) — dort sind Punkte reine Trenner. Jeder andere
    Punkt bleibt Dezimalpunkt (``1.5`` -> 1,5). Begruendung: Der deutsche Export
    ist der dokumentierte Hauptfall (siehe :func:`_decode`), und ohne diese
    Regel las ``float()`` ``1.500`` still als 1,5 — ein Faktor-1000-Fehler ohne
    Fehlermeldung. Formen, die keine Gruppierung sein KOENNEN, bleiben dagegen
    unveraendert lesbar, damit Dateien aus englischsprachigen Werkzeugen nicht
    brechen. Restrisiko bewusst akzeptiert: ein englisches ``1.500`` (gemeint:
    1,5) wird als 1500 gelesen — deshalb ist die Gruppierungsform eng gefasst.

    Nicht-endliche Werte (``inf``/``nan``) sind ein Zeilenfehler: ``float()``
    nimmt sie klaglos, ``jsonb`` kann sie nicht darstellen — der DB-Fehler
    traefe erst den Schreibpfad.
    """
    text = raw.replace(" ", "")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    elif _GROUPED_RE.match(text):
        text = text.replace(".", "")
    try:
        value = float(text)
    except ValueError:
        raise _CellError("invalid_number", column) from None
    if not math.isfinite(value):
        raise _CellError("invalid_number", column)
    return int(value) if value.is_integer() else value


def _parse_with_formats(raw: str, formats: tuple[str, ...]):
    for fmt in formats:
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def _coerce_date(raw: str, column: str | None) -> str:
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        parsed = _parse_with_formats(raw, _DATE_FORMATS)
        if parsed is None:
            raise _CellError("invalid_date", column) from None
        return parsed.date().isoformat()


def _coerce_time(raw: str, column: str | None) -> str:
    try:
        return time.fromisoformat(raw).isoformat()
    except ValueError:
        parsed = _parse_with_formats(raw, _TIME_FORMATS)
        if parsed is None:
            raise _CellError("invalid_time", column) from None
        return parsed.time().isoformat()


def _coerce_boolean(raw: str, column: str | None) -> bool:
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise _CellError("invalid_boolean", column)


def _coerce_option(template: FieldTemplate, raw: str, column: str | None) -> str:
    """Slug oder Label einer aktiven Option → Slug (das Wire-Format von ``data_json``)."""
    if raw == "":
        raise _CellError("invalid_option", column)
    options = [option for option in (template.options_json or []) if isinstance(option, dict)]
    for option in options:
        if not option.get("is_active", True):
            continue
        label = option.get("label")
        if raw == option.get("slug") or (label and raw.casefold() == str(label).casefold()):
            return option["slug"]
    raise _CellError("invalid_option", column)


# Refs #1805: Die Kontaktstufen-Labels wurden lebensweltlich umbenannt
# ("Identifiziert"/"Qualifiziert" → "Nur Pseudonym"/"Mit Zusatzangaben"). Der
# CSV-Export schreibt das ANZEIGE-Label (services/system/export.py:170), der
# Import akzeptiert Wert ODER Label — jede vor der Umbenennung erzeugte Datei
# traegt also die Altbezeichnung. CSV ist ein Datenvertrag mit Bestandsdateien
# der Einrichtungen (Konzept §3.1), darum bleiben die Alt-Labels dauerhaft
# lesbar; geschrieben wird ausschliesslich die neue Form.
_LEGACY_CONTACT_STAGE_LABELS: dict[str, str] = {
    "identifiziert": Client.ContactStage.IDENTIFIED.value,
    "qualifiziert": Client.ContactStage.QUALIFIED.value,
}


def _coerce_choice(raw: str, choices, column: str | None, legacy_labels: dict[str, str] | None = None) -> str:
    """Wert oder Anzeigename einer ``TextChoices``-Konstante → Wert.

    ``legacy_labels`` bildet abgeloeste Anzeigenamen (casefold) auf den Wert
    ab, damit eine Label-Umbenennung keine Bestandsdatei unlesbar macht.
    """
    for value, label in choices.choices:
        if raw == value or raw.casefold() == str(label).casefold():
            return value
    if legacy_labels is not None:
        legacy_value = legacy_labels.get(raw.casefold())
        if legacy_value is not None:
            return legacy_value
    raise _CellError("invalid_option", column)


def _is_date_only(raw: str) -> bool:
    try:
        date.fromisoformat(raw)
    except ValueError:
        return _parse_with_formats(raw, ("%d.%m.%Y",)) is not None
    return True


def _coerce_datetime(raw: str, column: str | None) -> datetime:
    """ISO-8601 oder ``TT.MM.JJJJ [HH:MM]`` → zeitzonenbewusster Zeitpunkt.

    Refs #3353: a clock time that runs twice needs the name of the pass behind
    it, as the event list writes it. An offset or a date without a time leaves
    no choice, so a name there is an error like on every other time.
    """
    clock, fold = split_pass_name(raw)
    parsed = _parse_datetime(clock)
    if parsed is None:
        clock_only = clock_before_trailing_words(raw)
        if clock_only is not None and not _is_date_only(clock_only):
            _refuse_unread_pass_name(_parse_datetime(clock_only), column)
        raise _CellError("invalid_datetime", column)
    if timezone.is_naive(parsed) and not _is_date_only(clock):
        return _resolve_clock_time(parsed, fold, column, "invalid_datetime")
    if fold is not None:
        raise _CellError("invalid_datetime", column)
    return timezone.make_aware(parsed, timezone.get_current_timezone()) if timezone.is_naive(parsed) else parsed


def _parse_datetime(clock: str) -> datetime | None:
    try:
        return datetime.fromisoformat(clock)
    except ValueError:
        return _parse_with_formats(clock, _DATETIME_FORMATS)


def _refuse_unread_pass_name(moment: datetime | None, column: str | None) -> None:
    """Name both pass names when a repeated time carries text that names none (Refs #3353)."""
    if moment is not None and timezone.is_naive(moment) and runs_twice(moment):
        raise _CellError("dst_ambiguous", column)


def _resolve_clock_time(moment: datetime, fold: int | None, column: str | None, unneeded_name_code: str) -> datetime:
    """Local clock time plus the optional name of its pass → aware instant (Refs #3353)."""
    if is_skipped(moment):
        raise _CellError("dst_nonexistent", column)
    has_choice = runs_twice(moment)
    if has_choice and fold is None:
        raise _CellError("dst_ambiguous", column)
    if fold is not None and not has_choice:
        raise _CellError(unneeded_name_code, column)
    return timezone.make_aware(moment.replace(fold=fold or 0), timezone.get_current_timezone())


def _coerce_occurred_at(values: dict, columns: dict) -> datetime:
    """The instant of an event row, within the range the pages can show (Refs #3353, #3463).

    At the edge of the calendar, such as the placeholder 01.01.0001, already the
    conversion between UTC and local time leaves the years 1 to 9999.
    """
    try:
        occurred_at = _join_date_and_time(values, columns)
    except (OverflowError, ValueError):
        raise _CellError(CONTACT_DATE_OUT_OF_RANGE, columns.get("occurred_at")) from None
    if not is_supported_contact_date(occurred_at):
        raise _CellError(CONTACT_DATE_OUT_OF_RANGE, columns.get("occurred_at"))
    return occurred_at


def _join_date_and_time(values: dict, columns: dict) -> datetime:
    """The instant from "Zeitpunkt" and, if mapped, "Uhrzeit" (Refs #3353).

    An empty time cell leaves "Zeitpunkt" as it is, so a date alone means
    midnight. If "Zeitpunkt" has a time of its own, both must name the same
    instant; neither replaces the other silently.
    """
    raw = values.get("occurred_at", "")
    if not raw:
        raise _CellError("required_missing", columns.get("occurred_at"))
    moment = _coerce_datetime(raw, columns.get("occurred_at"))
    raw_time = values.get("occurred_time", "")
    if not raw_time:
        return moment

    column = columns.get("occurred_time")
    clock, fold = split_pass_name(raw_time)
    # Not ``_coerce_time``: ISO also allows "14" or a time with an offset.
    parsed = _parse_with_formats(clock, _TIME_FORMATS)
    date_only = _is_date_only(raw)
    day = moment.date() if date_only else timezone.localtime(moment).date()
    if parsed is None:
        clock_only = clock_before_trailing_words(raw_time)
        named = _parse_with_formats(clock_only, _TIME_FORMATS) if clock_only is not None else None
        if named is not None:
            _refuse_unread_pass_name(datetime.combine(day, named.time()), column)
        raise _CellError("invalid_time", column)
    joined = _resolve_clock_time(datetime.combine(day, parsed.time()), fold, column, "invalid_time")
    # Timestamps: two times of the same zone compare equal whatever their ``fold``.
    if not date_only and joined.timestamp() != moment.timestamp():
        raise _CellError("time_conflict", column)
    return joined


def _coerce_field_value(template: FieldTemplate, raw: str, column: str | None):
    return get_spec(template.field_type).coerce_import(template, raw, column)


# ---------------------------------------------------------------------------
# Lauf
# ---------------------------------------------------------------------------


def _row_values(header: list[str], row: list[str], columns_map: dict[str, str]) -> tuple[dict, dict]:
    """``(ziel → Zellwert, ziel → Spaltenname)`` fuer eine Zeile."""
    values: dict[str, str] = {}
    columns: dict[str, str] = {}
    for index, column in enumerate(header):
        target = columns_map.get(column)
        if not target:
            continue
        cell = row[index] if index < len(row) else ""
        values[target] = (cell or "").strip()
        columns[target] = column
    return values, columns


def _collect_data_json(
    job: ImportJob, values: dict, columns: dict, templates: dict[str, FieldTemplate] | None = None
) -> dict:
    # run_import builds the lookup once per run; only a single-row caller leaves it out.
    if templates is None:
        templates = _dynamic_templates(job)
    data: dict[str, Any] = {}
    for target, raw in values.items():
        if not target.startswith(DATA_JSON_PREFIX):
            continue
        template = templates.get(target[len(DATA_JSON_PREFIX) :])
        if raw == "":
            continue
        if template is None:
            raise _CellError("invalid_value", columns.get(target))
        data[template.slug] = _coerce_field_value(template, raw, columns.get(target))
    return data


def _import_client_row(
    job: ImportJob, user, values: dict, columns: dict, templates: dict[str, FieldTemplate] | None = None
) -> None:
    pseudonym = values.get("pseudonym", "")
    if not pseudonym:
        raise _CellError("required_missing", columns.get("pseudonym"))

    payload: dict[str, Any] = {"pseudonym": pseudonym}
    if values.get("contact_stage"):
        payload["contact_stage"] = _coerce_choice(
            values["contact_stage"],
            Client.ContactStage,
            columns.get("contact_stage"),
            legacy_labels=_LEGACY_CONTACT_STAGE_LABELS,
        )
    if values.get("age_cluster"):
        payload["age_cluster"] = _coerce_choice(values["age_cluster"], Client.AgeCluster, columns.get("age_cluster"))
    if job.document_type_id:
        payload["document_type"] = job.document_type
        payload["data_json"] = _collect_data_json(job, values, columns, templates)

    create_client(job.facility, user, **payload)


def _import_event_row(
    job: ImportJob,
    user,
    values: dict,
    columns: dict,
    templates: dict[str, FieldTemplate] | None = None,
    locked_persons: dict | None = None,
) -> None:
    occurred_at = _coerce_occurred_at(values, columns)

    pseudonym = values.get("client_pseudonym", "")
    if not pseudonym:
        raise _CellError("required_missing", columns.get("client_pseudonym"))
    # Refs #2014: dieselbe Schreib-Semantik wie
    # :func:`core.services.client.main.resolve_writable_client` — Widerruf ist
    # ``is_deleted=True`` (Papierkorb) ODER ``is_active=False`` (anonymisiert).
    # ``active()`` filtert nur die erste Haelfte; die K-Anon-Bridge
    # (:func:`core.retention.anonymization.anonymize_clients`) anonymisiert aber
    # gezielt OHNE Papierkorb. Ohne die zweite Bedingung haengt ein
    # Import-Commit frischen Klartext an einen bereits redigierten Menschen —
    # deterministisch, ohne Race.
    #
    # Der Zeilenfehler bleibt bewusst ``unknown_client`` statt eines eigenen
    # Codes: fuer einen Schreibzugriff ist eine widerrufene Person nicht
    # adressierbar, und ein trennscharfer Code verriete der importierenden
    # Person, dass es unter diesem Pseudonym eine geloeschte Akte GIBT.
    persons = Client.objects.for_facility(job.facility).active().filter(pseudonym=pseudonym, is_active=True)
    if locked_persons is not None:
        # Refs #3258: only the person the run locked under this pseudonym. A
        # person that got it afterwards is not locked and counts as unknown.
        locked_pk = locked_persons.get(pseudonym)
        persons = persons.filter(pk=locked_pk) if locked_pk is not None else persons.none()
    client = persons.first()
    if client is None:
        raise _CellError("unknown_client", columns.get("client_pseudonym"))

    create_event(
        job.facility,
        user,
        job.document_type,
        occurred_at,
        _collect_data_json(job, values, columns, templates),
        client=client,
        # Every row names a person: with People off the row is refused instead
        # of being saved as an anonymous contact (Refs #2796).
        preserve_person_link=True,
    )


def _reproduces(message: str, value: str) -> bool:
    """Whether ``message`` contains ``value`` as a whole and not as part of a longer word.

    Refs #3353: a value such as "n" occurs in nearly every sentence ("nicht")
    without the sentence reproducing it. An edge of ``value`` that is a letter,
    digit or underscore must therefore not run on into one in the message; an
    edge of punctuation needs no boundary.
    """
    before = r"(?<!\w)" if re.match(r"\w", value) else ""
    after = r"(?!\w)" if re.search(r"\w\Z", value) else ""
    return re.search(before + re.escape(value) + after, message) is not None


def _pii_safe_message(message: str, row: list[str]) -> str:
    """Replace a message from the service layer that reproduces a cell value.

    A hit is broad on purpose: any non-empty cell value of the row, wherever it
    stands in the message as a whole. A false alarm only costs detail, a missed
    value would put personal data into ``result_json``.
    """
    for cell in row:
        value = (cell or "").strip()
        if value and _reproduces(message, value):
            return str(_GENERIC_MESSAGE)
    return message


def _error_entry(row_number: int, column: str | None, code: str, row: list[str], message: str | None = None) -> dict:
    """Build one entry of the error report.

    Refs #3353: the fixed text of the code carries no cell value and stays as it
    is; a short value such as "n" would otherwise hide nearly every text. Any
    other message passes the filter.
    """
    text = str(ERROR_MESSAGES.get(code, _GENERIC_MESSAGE))
    if message is not None and message != text:
        text = _pii_safe_message(message, row)
    return {
        "row": row_number,
        "column": column or "",
        "code": code,
        "message": text,
    }


def _classify_cell_error(exc: Exception) -> _ClassifiedImportError:
    cell_error = cast(_CellError, exc)
    return _ClassifiedImportError(cell_error.column, cell_error.code)


def _classify_integrity_error(_exc: Exception) -> _ClassifiedImportError:
    # ``str(exc)`` trägt DB-DETAIL inklusive Zellwert — nie übernehmen.
    return _ClassifiedImportError(None, "duplicate")


def _raise_if_connection_needs_rollback() -> None:
    """Bricht bei gescheitertem Zeilen-Savepoint den gesamten Lauf ab."""
    if connection.needs_rollback:
        # Ab hier würde jede Folgequery nur einen weiteren DatabaseError
        # erzeugen. Der bare Re-Raise erhält den ursprünglichen Fehler.
        raise


def _classify_database_error(_exc: Exception) -> _ClassifiedImportError:
    # Dieser Handler steht in der Tabelle NACH IntegrityError. Der Rollback-
    # Guard darf deshalb erst hier laufen; sonst änderte sich dessen Priorität.
    _raise_if_connection_needs_rollback()
    # Auch hier nie ``str(exc)``: Postgres-DETAIL kann den Zellwert enthalten.
    return _ClassifiedImportError(None, "invalid_value")


def _classify_validation_error(exc: Exception) -> _ClassifiedImportError:
    validation_error = cast(ValidationError, exc)
    message = " ".join(str(part) for part in validation_error.messages) if validation_error.messages else None
    return _ClassifiedImportError(None, "validation", message)


def _classify_permission_error(exc: Exception) -> _ClassifiedImportError:
    return _ClassifiedImportError(None, "permission", str(exc) or None)


def _classify_value_error(exc: Exception) -> _ClassifiedImportError:
    return _ClassifiedImportError(None, "invalid_value", str(exc) or None)


type _ImportErrorClassifier = Callable[[Exception], _ClassifiedImportError]

_IMPORT_ERROR_CLASSIFIERS: tuple[tuple[type[Exception], _ImportErrorClassifier], ...] = (
    (_CellError, _classify_cell_error),
    (IntegrityError, _classify_integrity_error),
    (DatabaseError, _classify_database_error),
    (ValidationError, _classify_validation_error),
    (PermissionDenied, _classify_permission_error),
    (ValueError, _classify_value_error),
)


def _classify_import_error(exc: Exception) -> _ClassifiedImportError:
    """Klassifiziert den ersten passenden Fehlertyp in stabiler Reihenfolge."""
    for exception_type, classifier in _IMPORT_ERROR_CLASSIFIERS:
        if isinstance(exc, exception_type):
            return classifier(exc)
    logger.exception("unexpected_import_error")
    return _ClassifiedImportError(None, "unexpected_error", str(ERROR_MESSAGES["unexpected_error"]))


def _mapped_columns(job: ImportJob) -> dict[str, str]:
    """Liefert die persistierte Zuordnung oder weist einen ungemappten Lauf ab."""
    columns_map = (job.mapping_json or {}).get("columns") or {}
    if not columns_map:
        raise ValidationError(_("Für diesen Importlauf ist noch keine Spaltenzuordnung hinterlegt."))
    return columns_map


def _validate_persisted_mapping(job: ImportJob, header: list[str]) -> dict[str, str]:
    """Revalidiert die gespeicherte Zuordnung gegen den aktuellen Zielbestand."""
    columns_map = _mapped_columns(job)
    known = {target.key: target for target in available_targets(job)}
    assigned: set[str] = set()
    for column, target in columns_map.items():
        _validate_mapping_entry(column, target, header, known, assigned, persisted=True)
        assigned.add(target)
    _validate_required_mappings(known, assigned)
    return columns_map


def _execute_import_row(
    job: ImportJob,
    user,
    values: dict,
    columns: dict,
    templates: dict[str, FieldTemplate],
    locked_persons: dict | None = None,
) -> None:
    """Importiert eine Zeile innerhalb ihres eigenen Savepoints."""
    # Ohne den inneren Savepoint vergiftet ein IntegrityError die äußere
    # Transaktion, und der Probelauf könnte nur den ersten Fehler melden.
    with transaction.atomic():
        if job.target_type == ImportJob.TargetType.CLIENT:
            _import_client_row(job, user, values, columns, templates)
        else:
            _import_event_row(job, user, values, columns, templates, locked_persons)


def _lock_named_persons(job: ImportJob, header: list[str], rows, columns_map: dict[str, str]) -> dict:
    """Lock every person the file names before the first row (Refs #3258).

    Each row locks its person and then writes its audit row under the chain
    lock, which stays held until the run ends. The audit prune locks the
    persons its expired entries name and then waits for that chain lock; a
    later row that only now asked for such a person closed a cycle. Gate
    first, then the persons in primary-key order, as the prune does.

    Returns pseudonym -> primary key of the locked persons. The rows resolve
    their person through it: a locked person keeps its pseudonym until the
    run ends, a person renamed or created with one of these pseudonyms after
    the lock is not in it.
    """
    pseudonyms = {_row_values(header, row, columns_map)[0].get("client_pseudonym") for _row_number, row in rows}
    pseudonyms.discard(None)
    pseudonyms.discard("")
    if not pseudonyms:
        return {}
    lock_dynamic_protection(job.facility_id)
    persons = Client.objects.for_facility(job.facility).filter(pseudonym__in=pseudonyms)
    return dict(persons.order_by("pk").select_for_update().values_list("pseudonym", "pk"))


def _all_rows_at_midnight(header: list[str], rows, columns_map: dict[str, str]) -> bool:
    """Whether the file has several rows and every one lies at 00:00 local time (Refs #3353).

    Reads the time only: a row that fails for another reason still counts, one
    without a readable time does not lie at midnight.
    """
    if len(rows) < 2:
        return False
    for _row_number, row in rows:
        try:
            occurred_at = timezone.localtime(_coerce_occurred_at(*_row_values(header, row, columns_map)))
        except _CellError:
            return False
        if occurred_at.time() != time.min:
            return False
    return True


def _rows_of_other_types(job: ImportJob, header: list[str], rows) -> dict[str, Any] | None:
    """Rows of the own event list that name another document type than the chosen one (Refs #3353).

    The import files every row under the chosen type. The result keeps the
    number of rows and the primary keys of the types this facility knows, never
    a name from the file.
    """
    language = _own_list_language(header)
    if language is None or job.document_type is None or _OWN_LIST_TYPE_COLUMNS[language] not in header:
        return None
    column = header.index(_OWN_LIST_TYPE_COLUMNS[language])
    # The export writes an apostrophe before a name that starts like a formula.
    names = [row[column].strip().removeprefix("'") for _row_number, row in rows]
    others = [name for name in names if name and name != job.document_type.name.strip().removeprefix("'")]
    if not others:
        return None
    known = DocumentType.objects.for_facility(job.facility).filter(
        entity_type=DocumentType.EntityType.EVENT, name__in=set(others)
    )
    return {"rows": len(others), "ids": [str(pk) for pk in known.order_by("name").values_list("pk", flat=True)]}


def other_type_names(job: ImportJob, user) -> list[str]:
    """Names of the other types the dry run found, as far as *user* may see them."""
    ids = ((job.result_json or {}).get("other_types") or {}).get("ids", [])
    visible = DocumentType.objects.for_facility(job.facility).filter(
        pk__in=ids, sensitivity__in=allowed_sensitivities_for_user(user)
    )
    return list(visible.order_by("name").values_list("name", flat=True))


def run_import(job: ImportJob, user, *, commit: bool = False) -> dict:
    """Fuehrt den Lauf aus — Probelauf (``commit=False``) oder Uebernahme.

    Ergebnis (auch in ``job.result_json``)::

        {"summary": {"rows", "created", "errors", "committed"},
         "errors": [{"row", "column", "code", "message"}]}

    ``midnight_rows`` with the number of rows is added only if several event
    rows all lie at 00:00; the preview then points to the target "Uhrzeit".
    ``other_types`` (``{"rows", "ids"}``) is added only if the own event list
    names other document types than the chosen one.

    ``row`` zaehlt die Zeile in der Datei inklusive Kopfzeile (erste Datenzeile
    = 2, unter der Infozeile der eigenen Ereignisliste = 3), damit die Nummer zu
    dem passt, was die Anwenderin in Excel sieht.
    """
    if job.is_final:
        raise ValidationError(_("Der Importlauf ist bereits abgeschlossen."))

    header, rows = _read_numbered_rows(job)
    columns_map = _validate_persisted_mapping(job, header)
    templates = _dynamic_templates(job)

    errors: list[dict] = []
    created = 0
    with transaction.atomic():
        row_options = {}
        if job.target_type == ImportJob.TargetType.EVENT:
            row_options["locked_persons"] = _lock_named_persons(job, header, rows, columns_map)
        for row_number, row in rows:
            values, columns = _row_values(header, row, columns_map)
            try:
                _execute_import_row(job, user, values, columns, templates, **row_options)
            except Exception as exc:  # noqa: BLE001 - Zeilen-Savepoint isoliert Fremdfehler; Klassifizierer loggt sie.
                classified = _classify_import_error(exc)
                errors.append(
                    _error_entry(
                        row_number,
                        classified.column,
                        classified.code,
                        row,
                        message=classified.message,
                    )
                )
            else:
                created += 1

        committed = commit and not errors
        if not committed:
            # MUSS die letzte Anweisung im Block sein — danach lehnt Django
            # jede weitere Query in dieser Transaktion ab.
            transaction.set_rollback(True)

    result: dict[str, Any] = {
        "summary": {
            "rows": len(rows),
            "created": created,
            "errors": len(errors),
            "committed": committed,
        },
        "errors": errors,
    }
    if job.target_type == ImportJob.TargetType.EVENT and _all_rows_at_midnight(header, rows, columns_map):
        result["midnight_rows"] = len(rows)
    if job.target_type == ImportJob.TargetType.EVENT and (other_types := _rows_of_other_types(job, header, rows)):
        result["other_types"] = other_types
    job.result_json = result
    job.status = ImportJob.Status.COMMITTED if committed else ImportJob.Status.VALIDATED
    job.save(update_fields=["result_json", "status", "updated_at"])
    return result


def _lock_job(job: ImportJob) -> None:
    """Liest die Job-Zeile unter Zeilen-Lock neu und synchronisiert ``job``.

    Der Wizard laeuft ueber mehrere Requests, und jeder POST arbeitet auf einer
    eigenen, in der View geladenen Instanz. Entschiede der Statusuebergang auf
    diesem In-Memory-Snapshot, importierte ein Doppelklick auf „Uebernehmen" die
    Datei zweimal, und ein spaeter eintreffendes ``abort_import`` schriebe einen
    bereits uebernommenen Lauf auf ``ABORTED`` um. Auch Zuordnung,
    Dokumentationstyp und die weiteren verarbeitungsrelevanten Felder muessen
    vom gesperrten Datensatz stammen: sonst koennte ein Commit zwar den frischen
    Status, aber die alte Zuordnung seiner View-Instanz verwenden.

    ``probe_import``, ``commit_import`` und ``abort_import`` laufen deshalb
    ueber DENSELBEN Lock: der zweite Request blockiert, liest danach den
    vollstaendigen Verarbeitungsstand und faellt in den Guard beziehungsweise
    arbeitet mit der zuletzt bestaetigten Zuordnung.

    Muster wie ``core.services.case.workitems`` — Neuladen innerhalb der
    Transaktionsklammer, mit explizitem ``facility_id``-Filter, damit Tenant-
    und RLS-Isolation greifen. Der Aufrufer MUSS in ``transaction.atomic``
    stehen (sonst ist ``select_for_update`` wirkungslos bzw. ein Fehler).
    """
    from core.services.dynamic_protection import lock_dynamic_protection

    lock_dynamic_protection(job.facility_id)
    locked = ImportJob.objects.select_for_update().get(pk=job.pk, facility_id=job.facility_id)
    job.status = locked.status
    job.result_json = locked.result_json
    job.storage_filename = locked.storage_filename
    job.original_filename_encrypted = locked.original_filename_encrypted
    job.mapping_json = locked.mapping_json
    job.document_type_id = locked.document_type_id
    job._state.fields_cache.pop("document_type", None)
    job.target_type = locked.target_type
    job.updated_at = locked.updated_at


def probe_import(job: ImportJob, user, mapping: dict[str, str]) -> dict:
    """Zuordnung speichern und den Probelauf fahren — unter demselben Lock.

    Der Mapping-Schritt schreibt den Status (``apply_mapping`` -> MAPPED,
    ``run_import`` -> VALIDATED) und gehoert damit in dieselbe Serialisierung
    wie :func:`commit_import`/:func:`abort_import`. Ohne den Lock entschieden
    beide Schritte auf dem In-Memory-Snapshot der View: waehrend ein paralleler
    Commit laeuft, sieht der Mapping-POST noch VALIDATED, laeuft durch und
    schreibt den bereits uebernommenen Lauf auf MAPPED/VALIDATED zurueck — die
    Datei wuerde ein zweites Mal importiert und der Endzustand waere
    widerspruechlich (Refs #1793).

    ``apply_mapping`` und ``run_import`` bleiben selbst lock-frei: die
    Lock-Verantwortung traegt wie bei ``commit_import`` der Aufrufer, ihre
    ``is_final``-Pruefungen sind die zweite Linie.
    """
    with transaction.atomic():
        _lock_job(job)
        apply_mapping(job, mapping)
        return run_import(job, user, commit=False)


class ImportPreviewConflictError(ValidationError):
    """The submitted preview is no longer current."""


def commit_import(job: ImportJob, user, *, preview_version: str | None = None) -> ImportJob:
    """Commit a clean run, binding browser confirmations to their preview."""
    with transaction.atomic():
        _lock_job(job)
        if job.status != ImportJob.Status.VALIDATED:
            raise ValidationError(_("Der Importlauf muss zuerst fehlerfrei geprüft werden."))
        if preview_version is not None and preview_version != job.updated_at.isoformat():
            raise ImportPreviewConflictError(
                _("Der Probelauf wurde wiederholt. Bitte prüfen Sie die aktuelle Vorschau.")
            )
        if job.error_count:
            raise ValidationError(_("Der Importlauf enthält Fehler und kann nicht übernommen werden."))
        # ``run_import`` klammert sich hier als Savepoint ein; sein
        # ``set_rollback(True)`` im Fehlerfall rollt deshalb nur diesen
        # Savepoint zurueck, nicht den Lock.
        result = run_import(job, user, commit=True)

    if not result["summary"]["committed"]:
        # Zwischen Probelauf und Uebernahme hat sich der Datenbestand geaendert
        # (z. B. Pseudonym inzwischen vergeben) — nichts wurde geschrieben.
        # Bewusst NACH dem atomic-Block: die Daten sind zurueckgerollt, der
        # frische Fehlerbericht in ``result_json`` soll aber erhalten bleiben,
        # weil die Detailseite ihn anzeigt.
        raise ValidationError(_("Beim Übernehmen sind Fehler aufgetreten — es wurde nichts gespeichert."))

    delete_import_file(job)
    job.storage_filename = ""
    job.original_filename_encrypted = {}
    job.save(update_fields=["storage_filename", "original_filename_encrypted", "updated_at"])

    audit_event(
        AuditLog.Action.IMPORT_COMMITTED,
        user=user,
        facility=job.facility,
        target_obj=job,
        detail={
            "target_type": job.target_type,
            "rows": result["summary"]["rows"],
            "created": result["summary"]["created"],
        },
    )
    return job


def abort_import(job: ImportJob, user, *, reason: str = "user", raise_on_file_error: bool = False) -> ImportJob:
    """Abort under the commit lock; strict deletion failures preserve the job.

    Retention opts into strict file deletion so a later run can retry the
    original reference instead of certifying an incomplete cleanup (Refs #2583).
    """
    with transaction.atomic():
        _lock_job(job)
        if job.is_final:
            raise ValidationError(_("Der Importlauf ist bereits abgeschlossen."))

        if raise_on_file_error:
            delete_import_file(job, raise_on_error=True)
        else:
            delete_import_file(job)
        job.storage_filename = ""
        job.original_filename_encrypted = {}
        job.status = ImportJob.Status.ABORTED
        job.save(update_fields=["storage_filename", "original_filename_encrypted", "status", "updated_at"])

    audit_event(
        AuditLog.Action.IMPORT_ABORTED,
        user=user,
        facility=job.facility,
        target_obj=job,
        detail={"target_type": job.target_type, "reason": reason},
    )
    return job


def cleanup_stale_import_jobs(facility, now=None, *, failed_ids=None) -> int:
    """Clean stale jobs and return the successful cleanup count.

    Supplying ``failed_ids`` enables strict file deletion: failed jobs retain
    their references, are counted separately, and do not stop other jobs.

    Ein nicht abgeschlossener Lauf haelt eine verschluesselte Datei mit
    Klientendaten auf der Disk. Nach :data:`STALE_DAYS` gilt er als aufgegeben:
    Datei weg, Status ``ABORTED``, Audit mit ``reason=stale``. Die Job-Zeile
    selbst bleibt als PII-freie Spur stehen (kein Hard-Delete) — Gegenstueck zu
    ``cleanup_stale_proposals``, das echte Waisen loescht, weil dort kein
    Vorgang dokumentiert bleiben muss.
    """
    if facility is None:
        raise ValueError("Facility ist für die Import-Bereinigung erforderlich.")

    cutoff = (now or timezone.now()) - timedelta(days=STALE_DAYS)
    queryset = ImportJob.objects.for_facility(facility)
    stale = queryset.exclude(status__in=ImportJob.FINAL_STATUSES).filter(created_at__lt=cutoff)

    count = 0
    # Bewusst materialisiert statt ``.iterator()``: die Schleife aendert genau
    # die Spalte, auf die das Queryset filtert — ein offener Cursor waere von
    # den eigenen Updates abhaengig.
    for job in list(stale):
        # ``user=None``: der Cron-Lauf hat keinen Akteur (Muster
        # ``prune_offline_client_revocations``/``audit_event``-Doku).
        try:
            abort_import(job, None, reason="stale", raise_on_file_error=failed_ids is not None)
        except OSError:
            if failed_ids is None:
                raise
            failed_ids.add(job.pk)
            logger.exception("Stale import file deletion failed; job %s remains retryable", job.pk)
            continue
        count += 1
    return count
